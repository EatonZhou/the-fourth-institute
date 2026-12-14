"""Stored rows of the prepared Resident inputs and the approval each may carry."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from management_common.location_records import located_record
from management_common.portal.database import _database_schema


@dataclass(frozen=True)
class Approval:
    route: tuple[str, ...]
    credentials: tuple[tuple[str, str], ...]

    @property
    def recipient(self) -> str:
        return self.route[-1]

    def next_hop(self, resident_id: str) -> str:
        if resident_id not in self.route[:-1]:
            return ""
        return self.route[self.route.index(resident_id) + 1]

    def stored(self) -> str:
        return json.dumps([self.route, self.credentials], separators=(",", ":"))


def ensure_schema(connection: Any) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS resident_prepared_inputs (
            message_id TEXT PRIMARY KEY,
            resident_id TEXT NOT NULL REFERENCES residents(resident_id) ON DELETE CASCADE,
            issuer TEXT NOT NULL,
            intent_json JSONB NOT NULL,
            intent_identity TEXT NOT NULL,
            approval_json JSONB NOT NULL DEFAULT 'null',
            status TEXT NOT NULL CHECK (status IN ('prepared', 'released', 'cancelled')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            settled_at TIMESTAMPTZ
        )
    """)


def read_row(connection: Any, message_id: str) -> Mapping[str, Any] | None:
    return select_row(connection, message_id).fetchone()


def select_row(connection: Any, message_id: str):
    schema = _database_schema("society")
    return connection.execute(
        f'SELECT resident_id, issuer, intent_json, intent_identity, approval_json, status FROM "{schema}".resident_prepared_inputs WHERE message_id=%s',
        (message_id,),
    )


def admission_identity(connection, resident_id: str, message_id: str):
    """Read both constraints on an authored ID in one snapshot, before preparation."""
    schema = _database_schema("society")
    row = connection.execute(f"""
        SELECT scope.actor, scope.descriptor, to_jsonb(prepared) AS intent
        FROM (VALUES (%s::text, %s::text)) AS candidate(resident_id, message_id)
        LEFT JOIN "{schema}".input_scopes scope USING(resident_id, message_id)
        LEFT JOIN "{schema}".resident_prepared_inputs prepared ON prepared.message_id=candidate.message_id
    """, (resident_id, message_id)).fetchone()
    scope = {"actor": row["actor"], "profile": located_record(row["descriptor"])} if row["actor"] is not None else {}
    return scope, row["intent"]


def stored_approval(row: Mapping[str, Any]) -> Approval | None:
    if not row["approval_json"]:
        return None
    route, credentials = row["approval_json"]
    return Approval(tuple(route), tuple(map(tuple, credentials)))


def open_for_issuer(connection: Any, resident_id: str, message_id: str, issuer: str) -> bool:
    row = read_row(connection, message_id)
    if not row or row["issuer"] != issuer or row["status"] != "prepared":
        return False
    approval = stored_approval(row)
    return resident_id == (approval.recipient if approval else row["resident_id"])
