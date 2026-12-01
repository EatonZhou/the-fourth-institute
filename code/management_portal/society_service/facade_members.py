"""Relay targets derived from the roles in a live Family definition."""
from typing import Any


def read_many(connection: Any, resident_ids: list[str]) -> dict[str, list[str]]:
    rows = connection.execute("""
        SELECT facade.resident_id AS facade_id, targets.resident_id AS member_id
        FROM family_residents facade JOIN families f USING (family_id)
        LEFT JOIN family_residents targets ON targets.family_id = f.family_id
            AND targets.role IN ('member', 'steward')
        WHERE facade.role = 'facade' AND f.deleted_at IS NULL
            AND facade.resident_id = ANY(%s)
        ORDER BY facade.resident_id, targets.resident_id
    """, (resident_ids,)).fetchall()
    members = {}
    for row in rows:
        targets = members.setdefault(row["facade_id"], [])
        if row["member_id"]:
            targets.append(row["member_id"])
    return members


def read(connection: Any, resident_id: str) -> list[str]:
    return read_many(connection, [resident_id]).get(resident_id, [])
