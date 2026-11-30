"""Authoritative recipients of a facade's relayed inputs."""
from __future__ import annotations

from typing import Any

from ..identity.resource_ids import validate_id


def ensure_schema(connection: Any) -> None:
    """Install and backfill once, under the Lineage schema initialization lock."""
    exists = connection.execute(
        "SELECT to_regclass(quote_ident(current_schema()) || '.facade_members') AS relation"
    ).fetchone()["relation"]
    if exists is not None:
        return
    connection.execute("""
        CREATE TABLE facade_members (
            facade_id TEXT NOT NULL REFERENCES residents(resident_id)
                ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
            member_id TEXT NOT NULL REFERENCES residents(resident_id)
                ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
            PRIMARY KEY (facade_id, member_id),
            CHECK (facade_id <> member_id))
    """)
    connection.execute("CREATE INDEX facade_members_member_idx ON facade_members(member_id)")
    connection.execute("""
        INSERT INTO facade_members(facade_id,member_id)
        SELECT facade.resident_id, target.resident_id
        FROM family_residents facade
        JOIN families f USING(family_id)
        JOIN family_residents target USING(family_id)
        WHERE f.deleted_at IS NULL AND facade.role='facade'
          AND target.role IN ('member','steward')
    """)


def read(connection: Any, resident_id: str) -> list[str]:
    return [row["member_id"] for row in connection.execute(
        "SELECT member_id FROM facade_members WHERE facade_id=%s ORDER BY member_id",
        (resident_id,),
    ).fetchall()]


def read_many(connection: Any, resident_ids: list[str]) -> dict[str, list[str]]:
    members: dict[str, list[str]] = {resident_id: [] for resident_id in resident_ids}
    for row in connection.execute(
        "SELECT facade_id, member_id FROM facade_members WHERE facade_id=ANY(%s) ORDER BY facade_id, member_id",
        (resident_ids,),
    ).fetchall():
        members[row["facade_id"]].append(row["member_id"])
    return members


def normalize(resident_id: str, member_ids: list[str]) -> list[str]:
    facade_id = validate_id(resident_id, "resident").resource_id
    if not isinstance(member_ids, list):
        raise ValueError("member_ids 必须为数组")
    members = sorted({validate_id(member_id, "resident").resource_id for member_id in member_ids})
    if facade_id in members:
        raise ValueError("门面不能将自己设为转交成员")
    return members


def replace(connection: Any, resident_id: str, member_ids: list[str]) -> list[str]:
    """Replace the complete target set in the enclosing write transaction."""
    return replace_many(connection, {resident_id: member_ids})[resident_id]


def replace_many(connection: Any, replacements: dict[str, list[str]]) -> dict[str, list[str]]:
    """Replace several facade rosters atomically with one lock and batched writes."""
    normalized = {facade: normalize(facade, members) for facade, members in sorted(replacements.items())}
    if not normalized:
        return {}
    # Serialize replacements for every facade: two separately acyclic edits
    # must not introduce a cycle when they commit together.
    connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':facade-members', 0))"
    )
    facade_ids = list(normalized)
    pairs = [(facade, member) for facade, members in normalized.items() for member in members]
    cycle = connection.execute("""
        WITH RECURSIVE edges(facade_id, member_id) AS (
            SELECT facade_id, member_id FROM facade_members
            WHERE NOT (facade_id = ANY(%s::text[]))
            UNION ALL
            SELECT pair.facade_id, pair.member_id
            FROM unnest(%s::text[], %s::text[]) AS pair(facade_id, member_id)
        ), walk(start_id, current_id) AS (
            SELECT facade_id, member_id FROM edges
            UNION
            SELECT walk.start_id, edges.member_id
            FROM walk JOIN edges ON edges.facade_id=walk.current_id
        )
        SELECT 1 AS found FROM walk WHERE start_id=current_id LIMIT 1
    """, (facade_ids, [a for a, _ in pairs], [b for _, b in pairs])).fetchone()
    if cycle:
        raise ValueError("门面转交成员不能形成闭环")
    connection.execute(
        "DELETE FROM facade_members WHERE facade_id=ANY(%s::text[])",
        (facade_ids,),
    )
    if pairs:
        connection.execute("""
            INSERT INTO facade_members(facade_id,member_id)
            SELECT * FROM unnest(%s::text[], %s::text[])
            ON CONFLICT DO NOTHING
        """, ([a for a, _ in pairs], [b for _, b in pairs]))
    return normalized
