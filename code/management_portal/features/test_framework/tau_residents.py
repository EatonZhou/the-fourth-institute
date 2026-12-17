from __future__ import annotations

import secrets
from psycopg.types.json import Jsonb
from pathlib import Path
from typing import Any

from management_common.clock import utc_now_iso_auto as _now_iso
from .storage import deployment, lock_key, store

from management_portal.features.test_framework.compatibility import test_actor

TAU_ACTOR = test_actor()


class TauResidentAssignments:
    """Owns the durable test-actor + module -> Resident slot mapping."""

    def __init__(self, state_root: Path):
        self.deployment = deployment(state_root)
        self.db = store()

    @staticmethod
    def _module(value):
        if not TAU_ACTOR:
            raise ValueError("Configure PORTAL_TEST_ACTOR before assigning test Residents")
        module_id = str(value or "").strip()
        if not module_id:
            raise ValueError("TAU Resident 映射必须提供 module_id")
        return module_id

    def _key(self, module):
        return lock_key("assignment", self.deployment, TAU_ACTOR, module)

    def _get(self, connection, module, *, lock=True):
        if lock:
            # Also serializes concurrent creation when no assignment exists.
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (self._key(module),))
        row = connection.execute(
            "SELECT assignment FROM tau_assignments WHERE deployment=%s AND actor=%s AND module_id=%s",
            (self.deployment, TAU_ACTOR, module),
        ).fetchone()
        return row[0] if row else None

    def _save(self, connection, value):
        connection.execute(
            """INSERT INTO tau_assignments (deployment, actor, module_id, assignment) VALUES (%s,%s,%s,%s)
               ON CONFLICT (deployment, actor, module_id) DO UPDATE SET assignment=excluded.assignment""",
            (self.deployment, TAU_ACTOR, value["module_id"], Jsonb(value)),
        )
        return value

    @staticmethod
    def _new_assignment(module_id: str, *, changed_by: str = "") -> dict[str, Any]:
        return {
            "actor": TAU_ACTOR,
            "module_id": module_id,
            "slot_id": secrets.token_hex(8),
            "resident_id": "",
            "lineage_id": "",
            "changed_by": changed_by,
            "updated_at": _now_iso(),
        }

    def assignment(self, module_id: str) -> dict[str, Any]:
        return self.list([module_id])[0]

    def list(self, module_ids: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
        return self._batch(module_ids)

    def _batch(self, module_ids, *, settings=None, changed_by=""):
        modules = dict.fromkeys(self._module(module) for module in module_ids)
        with self.db.transaction() as connection:
            for module in sorted(modules):
                current = self._get(connection, module)
                value = current or self._new_assignment(module, changed_by=changed_by)
                if settings and any(value.get(k) != v for k, v in settings.items()):
                    value.update(settings, configuration_id=secrets.token_hex(12),
                                 changed_by=changed_by, updated_at=_now_iso())
                    current = None
                if current is None:
                    self._save(connection, value)
                modules[module] = value
        return list(modules.values())

    def rotate(self, module_id: str, *, changed_by: str, backend_route_id: str = "") -> dict[str, Any]:
        return self._replace(self._module(module_id), changed_by, backend_route_id=backend_route_id)

    def replace_unusable_resident(self, module_id: str, *, expected_resident_id: str, changed_by: str):
        expected = str(expected_resident_id or "").strip()
        if not expected:
            raise ValueError("TAU Resident 替换必须提供 expected_resident_id")
        return self._replace(self._module(module_id), changed_by, expected=expected)

    def _replace(self, module, changed_by, *, expected=None, backend_route_id=""):
        # Serialize this module across the Society call without holding a database transaction.
        with self.db.database.advisory_lock(self._key(module)):
            with self.db.read() as connection:
                current = self._get(connection, module, lock=False)
            if expected and current and current.get("resident_id") != expected:
                return current
            self._release_assignment(current, actor=changed_by)
            replacement = self._new_assignment(module, changed_by=changed_by)
            if expected:
                for field in ("backend_route_id", "runtime_options", "configuration_id"):
                    if current and field in current:
                        replacement[field] = current[field]
            else:
                replacement["backend_route_id"] = str(backend_route_id or "").strip()
            with self.db.transaction() as connection:
                if self._get(connection, module, lock=False) != current:
                    raise RuntimeError("TAU Resident 映射已更换")
                return self._save(connection, replacement)

    @staticmethod
    def _release_assignment(assignment: dict | None, *, actor: str) -> None:
        if assignment and assignment.get('resident_id'):
            from management_portal.society_service.resident.handoff import release_resident
            release_resident(actor=actor, resident_id=assignment['resident_id'],
                             lineage_id=assignment['lineage_id'])

    def record_identity(self, module_id: str, *, resident_id: str, lineage_id: str,
                        expected_slot_id: str = "") -> dict[str, Any]:
        module = self._module(module_id)
        with self.db.transaction() as connection:
            current = self._get(connection, module) or self._new_assignment(module)
            if expected_slot_id and current["slot_id"] != expected_slot_id:
                raise RuntimeError("TAU 执行槽位已更换，旧创建回执不能覆盖新槽位")
            current.update(resident_id=str(resident_id or ""), lineage_id=str(lineage_id or ""),
                           updated_at=_now_iso())
            return self._save(connection, current)

    def configure(self, module_ids: list[str], *, backend_route_id: str, service_tier: str, changed_by: str):
        return self._batch(module_ids, changed_by=changed_by, settings={
            "backend_route_id": backend_route_id,
            "runtime_options": {"service_tier": service_tier},
        })

    @staticmethod
    def scopes(assignment: dict[str, Any]) -> tuple[str, str]:
        module_id = str(assignment["module_id"])
        slot_id = str(assignment["slot_id"])
        return (
            f"portal-tau:{TAU_ACTOR}:{module_id}:{slot_id}",
            f"portal-tau:{TAU_ACTOR}:{module_id}",
        )

    def registered(self) -> list[dict[str, Any]]:
        with self.db.read() as connection:
            return [row[0] for row in connection.execute(
                """SELECT assignment FROM tau_assignments WHERE deployment=%s AND actor=%s
                   AND assignment->>'resident_id' <> '' ORDER BY module_id""",
                (self.deployment, TAU_ACTOR),
            )]
