"""Effect recovery cleanup tasks: instructions to acknowledge once an activation settles."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from management_common.database.time import iso_time
from management_common.location_records import located_record
from .data_columns import json_column
from .. import background_tasks as tasks


def _effect_cleanup_row(row: Any) -> dict[str, Any]:
    return {"lineage_id": row["lineage_id"], "activation_key": row["activation_key"],
            "instructions": located_record(row["instructions_json"]), "created_at": iso_time(row["created_at"])}


class EffectCleanupQueue:
    """Queue of Effect recovery cleanup tasks."""

    def __init__(self, database: Any) -> None:
        self.database = database

    def enqueue_effect_cleanup(self, lineage_id: str, activation_key: str, instructions: dict[str, list[str]]) -> None:
        if not lineage_id or not activation_key or not isinstance(instructions, dict):
            raise ValueError("Effect cleanup requires its activation identity and caller mapping")
        for caller, ids in instructions.items():
            if not isinstance(caller, str) or not caller or not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
                raise ValueError("Effect cleanup instructions must map callers to instruction IDs")
        def enqueue(connection: Any) -> None:
            key = (lineage_id, activation_key)
            task = tasks.current(connection, tasks.EFFECT, key, writing=True)
            stored = task["payload"]["instructions"] if task else {}
            merged = deepcopy(stored)
            for caller, ids in instructions.items():
                merged[caller] = sorted(set(merged.get(caller, [])) | set(ids))
            if not task:
                tasks.admit(connection, tasks.EFFECT, key, {"instructions": merged})
            elif merged != stored:
                connection.execute(f"UPDATE {tasks.table()} SET payload=jsonb_set(payload,'{{instructions}}',%s::jsonb) "
                                   "WHERE kind=%s AND task_id=%s",
                                   (json_column(merged), tasks.EFFECT, task["task_id"]))
        self.database.write(enqueue)

    def effect_cleanup_task(self, lineage_id: str, activation_key: str) -> dict[str, Any] | None:
        with self.database.read() as connection:
            row = tasks.current(connection, tasks.EFFECT, (lineage_id, activation_key))
        return ({"lineage_id": lineage_id, "activation_key": activation_key,
                 "instructions": row["payload"]["instructions"], "created_at": iso_time(row["created_at"])}
                if row else None)

    def effect_cleanup_tasks(self, *, lineage_id: str | None = None, limit: int = 100,
                             after_key: tuple[str, str, str] | None = None) -> list[dict[str, Any]]:
        predicates, values = ["kind=%s", f"state IN {tasks.ACTIVE}"], [tasks.EFFECT]
        if lineage_id is not None:
            predicates.append("subject=%s")
            values.append(lineage_id)
        if after_key is not None:
            if len(after_key) != 3:
                raise ValueError("Effect cleanup cursor requires created_at, Lineage and activation")
            predicates.append("(created_at,subject,(payload->'key'->>1))>(%s,%s,%s)")
            values.extend(after_key)
        with self.database.read() as connection:
            rows = connection.execute(f"SELECT created_at,subject AS lineage_id,payload->'key'->>1 AS activation_key, "
                                      f"payload->'instructions' AS instructions_json FROM {tasks.table()} " +
                                      ("WHERE " + " AND ".join(predicates) + " " if predicates else "") +
                                      "ORDER BY created_at,lineage_id,activation_key LIMIT %s",
                                      (*values, max(1, min(int(limit), 1000))),).fetchall()
        return [_effect_cleanup_row(row) for row in rows]

    def complete_effect_cleanup(self, lineage_id: str, activation_key: str, *, expected_instructions: dict[str, list[str]]) -> bool:
        def acknowledge(c):
            task = tasks.current(c, tasks.EFFECT, (lineage_id, activation_key), writing=True)
            attempt = tasks.store.current_attempt()
            if attempt and attempt["kind"] == tasks.EFFECT and not tasks.store.owned_attempt(c, attempt):
                return False
            if not task or task["payload"]["instructions"] != expected_instructions:
                return False
            tasks.close(c, task)
            return True
        return self.database.write(acknowledge)
