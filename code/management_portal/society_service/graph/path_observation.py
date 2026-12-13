"""Paged graph observations join execution and effect owners without copying facts."""
from __future__ import annotations

from management_common.location_records import located_record

from .path_history import history
from typing import Any
from . import paths as trigger_paths


def observe(lineage_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    identity = str(payload.get("trigger_path_id") or "")
    offset = int(payload.get("offset", 0))
    limit = int(payload.get("limit", 50))
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError("Invalid Trigger Path page")
    if not identity:
        return trigger_paths.list_paths(lineage_id, limit=limit, cursor=payload.get("cursor"),
                                        resident_id=str(payload.get("resident_id") or ""),
                                        instruction_id=str(payload.get("instruction_id") or ""))
    artifact_key = str(payload.get("artifact_activation_key") or "")
    # One read snapshot keeps the pages, owner states and watch cursor consistent.
    with trigger_paths.data_store().database.snapshot() as connection:
        result = history(connection, lineage_id, identity, limit=limit, offset=offset)
        if result is None:
            raise KeyError(identity)
        steps = result["steps"]["items"]
        keys = [s["activation_key"] for s in steps if s["kind"] == "effect" and s["status"] not in trigger_paths.TERMINAL]
        current = {r["activation_key"]: located_record(r["checkpoint_json"]) for r in connection.execute(
            "SELECT activation_key,checkpoint_json FROM effect_work WHERE lineage_id=%s AND activation_key=ANY(%s)",
            (lineage_id, keys),
        ).fetchall()} if keys else {}
        if artifact_key:
            artifact = connection.execute(
                "SELECT result_json FROM trigger_path_steps WHERE trigger_path_id=%s AND kind='effect' AND activation_key=%s",
                (identity, artifact_key),
            ).fetchone()
            if artifact is None:
                raise KeyError(artifact_key)
            outputs = located_record(artifact["result_json"]).get("outputs") or {}
    from .disposition import can_resolve
    for step in steps:
        if step["activation_key"] in current:
            step["current"] = current[step["activation_key"]]
            step["resolution_required"] = can_resolve(lineage_id, step["activation_key"], step["current"])
    if artifact_key:
        from .artifacts import ArtifactStore
        result["artifact_output"] = ArtifactStore().read(lineage_id, artifact_key, outputs["artifact"]) if "artifact" in outputs else outputs
    return result
