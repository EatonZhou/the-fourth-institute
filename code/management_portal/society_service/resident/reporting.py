"""Society owns reporting intent; Execution receives only the materialized prompt."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from . import record_domain as records

from .reporting_policy import DEFAULT, normalize, configured, effective, prompt  # noqa: F401 - public policy surface


def _authorized(resident_id: str, actor: str, operation: str = "GetResidentSettings") -> dict:
    # Do not resolve a facade through its Router. Only this object's access is
    # relevant to its reporting configuration.
    from management_portal import permission_system
    from . import access as resident_access
    record = records.find_resident(resident_id)
    if not record or record.get("deleted_at"):
        raise KeyError("resident not found")
    if (not resident_access.can_manage_resident(record, actor, operation=operation)
            or not permission_system.allows(actor, operation, {"resident_id": resident_id})):
        raise PermissionError("无权访问该 Resident 的设置")
    records.require_resident_registration_ready(record)
    return record


def _policy_projection(record: dict) -> dict:
    from .reporting_policy import policy_for_record

    policy = policy_for_record(record)
    selected = {key: policy[key] for key in DEFAULT}
    digest = json.dumps([record["resident_id"], selected, policy["configured"]], sort_keys=True)
    return {
        "reporting": selected,
        "reporting_effective": policy,
        "reporting_revision": hashlib.sha256(digest.encode()).hexdigest(),
    }


def _application(resident_id: str, application: dict) -> dict:
    return {**application, "schema": "tfi.resident-application.v1",
            "items": [*application.get("items", []), {
                "path": "reporting", "status": "next_turn", "delivery": "unknown",
                "reason": "configured_for_future_input_without_delivery_observation",
                "source_resident_id": resident_id,
            }]}


def read(resident_id: str, actor: str) -> dict:
    from management_portal import permission_system
    from ..family import facade as family_facade; from . import access as resident_access, catalog as resident_catalog, execution_domain as execution

    with records.state_lock(resident_id):
        record = _authorized(resident_id, actor)
        reporting = _policy_projection(record)
        target_id = execution.settings_router_id(record) if family_facade.is_facade(record) else resident_id

    result = {"runtime_settings": {}, "application": {}, "settings_revision": "",
              "runtime_settings_access": "unavailable", "runtime_settings_resident_id": ""}
    if target_id:
        with records.state_lock(target_id):
            target = records.find_resident(target_id)
            if (target and not target.get("deleted_at")
                    and resident_access.resident_visible_to_actor(target, actor)
                    and permission_system.allows(actor, "GetResidentSettings", {"resident_id": target_id})
                    and resident_access.has_resident_workspace_authority(target, actor)
                    and resident_catalog.registration_ready(target)):
                result = execution.read_resident_runtime_settings(target_id, actor)
                result["runtime_settings_resident_id"] = target_id
                result["runtime_settings_access"] = "available"
    result.update(reporting, runtime_settings_revision=result["settings_revision"])
    result["application"] = _application(resident_id, result["application"])
    return result


def update(resident_id: str, actor: str, reporting: dict, *, expected_revision: str | None = None) -> dict:
    from .. import changes; from . import catalog as resident_catalog
    from ..errors import LineageConflictError

    policy = normalize(reporting)
    if expected_revision is not None and (not isinstance(expected_revision, str) or not expected_revision):
        raise ValueError("expected_revision must be a nonempty reporting revision")
    with records.state_lock(resident_id):
        record = _authorized(resident_id, actor, "UpdateResidentReporting")
        result = _policy_projection(record)
        if expected_revision is not None and expected_revision != result["reporting_revision"]:
            raise LineageConflictError("Resident reporting revision changed", resource="resident_reporting")
        changed = not result["reporting_effective"]["configured"] or policy != result["reporting"]
        if changed:
            resident_catalog.get_catalog().state_store.write_resident_reporting(resident_id, policy)
            changes.resident_changed(resident_id, scope="runtime")
            result = _policy_projection({**record, "reporting": policy})
        return {**result, "resident_id": resident_id, "next_turn_fields": ["reporting"] if changed else [],
                "application": _application(resident_id, {"reporting_revision": result["reporting_revision"]})}


