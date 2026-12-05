"""Relay targets derived from the roles in a live Family definition."""
from typing import Any


def read_rosters(connection: Any, resident_ids: list[str]):
    rows = connection.execute("""
        SELECT f.family_id, facade.resident_id AS facade_id, targets.resident_id AS member_id
        FROM family_residents facade JOIN families f USING (family_id)
        LEFT JOIN family_residents targets ON targets.family_id = f.family_id
            AND targets.role IN ('member', 'steward')
        WHERE facade.role = 'facade'
            AND facade.resident_id = ANY(%s)
        ORDER BY facade.resident_id, targets.resident_id
    """, (resident_ids,)).fetchall()
    members = {}
    for row in rows:
        _, targets = members.setdefault(row["facade_id"], (row["family_id"], []))
        if row["member_id"]:
            targets.append(row["member_id"])
    return members


def read_many(connection: Any, resident_ids: list[str]) -> dict[str, list[str]]:
    return {rid: members for rid, (_, members) in read_rosters(connection, resident_ids).items()}


def read(connection: Any, resident_id: str) -> list[str]:
    return read_many(connection, [resident_id]).get(resident_id, [])
