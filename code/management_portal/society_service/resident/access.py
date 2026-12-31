"""Collaboration access policy for an exact Resident identity."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import islice
from typing import Any

from management_common.actor_identity import canonical_actor_id
from management_common.principal.principal_core import actor_principal
from management_portal.permission_system import personal_ama
from management_portal.permission_system.access.portal_access_control import get_portal_access_store

from . import catalog as resident_catalog, lineage as resident_lineage
from ..domain_ports import resident_lineage_host_port


def can_manage_resident(record: dict[str, Any], actor: str, *, operation: str = "manage") -> bool:
    """A User, a Resident or the authenticated internal Portal service the personal AMA rule lets through.

    ``operation`` says which question the caller asks (``read`` or ``manage``).
    A personal AMA's Residents and branches are known only to their owner and
    the owner's AMA Residents (``personal_ama``, decision_bd5217d08c09). Reading also asks GetResident.
    """

    if not actor_can_manage_residents(actor):
        return False
    if not personal_access_reaches(record, actor, operation):
        return False
    if operation == "read":
        from management_portal import permission_system

        return permission_system.allows(actor, "GetResident", {"resident_id": record.get("resident_id")})
    return True


def personal_access_reaches(record, actor, operation):
    resource_id = str(record.get("resident_id") or "")
    action = "GetResident" if operation == "read" else "@full" if operation == "manage" else operation
    if record.get("personal_owner_id") and not personal_ama.acts_for(actor, record.get("personal_owner_id")) and operation in {"read", "manage"}:
        from .access_scope import action_for
        action = action_for(resource_id, action)
    return personal_ama.reaches(actor, record.get("personal_owner_id"), resource_id, action=action)


def resident_deliverable_to_actor(record: dict[str, Any], actor: str) -> bool:
    """Whether ``actor`` may deliver a message to the Resident: anyone may message a personal AMA, otherwise as reading.

    Delivery to someone else's AMA opens nothing else: its Conversation, state
    and queue stay unknown to the sender (``personal_ama``).
    """
    if str(record.get("personal_owner_id") or "").strip():
        return actor_can_manage_residents(actor)
    return resident_visible_to_actor(record, actor)


RESIDENT_ACTIONS = (
    "DeliverMessage", "UpdateResidentSettings", "UpdateResidentReporting", "SetIntakeOpen",
    "RestartSession", "CancelInput", "UpdateResident", "ApplyLineageChanges", "ForkResident",
)


def resident_allows(
    record: dict[str, Any], actor: str, *, actions: tuple[str, ...] = RESIDENT_ACTIONS,
) -> dict[str, bool]:
    """``{instruction: bool}`` for the Resident's buttons, each asking only its own instruction (decision_b820faf42218 §3.1)."""
    from management_portal import permission_system

    resident_id = str(record.get("resident_id") or "").strip()
    if not resident_id or not actor_can_manage_residents(actor):
        allowed = dict.fromkeys(actions, False)
        if "DeliverMessage" in actions and resident_id and resident_deliverable_to_actor(record, actor):
            allowed["DeliverMessage"] = permission_system.allows(actor, "DeliverMessage", {"resident_id": resident_id})
        return allowed
    # ForkResident is asked for a fork in this Resident's own Lineage.
    arguments = {"resident_id": resident_id, "lineage_id": str(record.get("lineage_id") or "").strip(),
                 "source_resident_id": resident_id}
    allowed = permission_system.allows_each(
        actor, tuple(name for name in actions if name not in {"SetIntakeOpen", "ApplyLineageChanges"}), arguments,
    )
    if "SetIntakeOpen" in actions:
        allowed["SetIntakeOpen"] = permission_system.allows(actor, "SetIntakeOpen", {"resident_ids": [resident_id]})
    if "ApplyLineageChanges" in actions:
        allowed["ApplyLineageChanges"] = False
    if "ApplyLineageChanges" in actions and arguments["lineage_id"]:
        # The delete button submits one operation, with both the Lineage and
        # Resident checks derived by the same owner as the actual Apply call.
        delete_arguments = resident_lineage_host_port.graph_permission_arguments({
            "lineage_id": arguments["lineage_id"],
            "operations": [{"op": "delete", "kind": "resident", "id": resident_id}],
        })
        allowed["ApplyLineageChanges"] = permission_system.allows(actor, "ApplyLineageChanges", delete_arguments)
    # Eligibility was checked once above. Only a foreign personal AMA
    # needs an additional, action-specific delegation check on this Resident.
    owner = record.get("personal_owner_id")
    if owner and not personal_ama.acts_for(actor, owner):
        from .access_scope import action_for_parameter
        for instruction in actions:
            if instruction == "DeliverMessage" or not allowed[instruction]:
                continue
            parameter = {"ForkResident": "source_resident_id", "SetIntakeOpen": "resident_ids", "ApplyLineageChanges": "delete_resident.resident_id"}.get(
                instruction, "resident_id",
            )
            action = action_for_parameter(instruction, parameter)
            allowed[instruction] = personal_ama.reaches(actor, owner, resident_id, action=action)
    return allowed


def manage_refusal(record: dict[str, Any]) -> Exception:
    """What to raise when ``can_manage_resident`` refused: someone else's personal AMA is not found."""
    if str(record.get("personal_owner_id") or "").strip():
        return personal_ama.NotFound(record.get("resident_id"))
    return PermissionError("需要有效的 Portal 登录身份")


def actor_can_manage_residents(actor: str) -> bool:
    """Actor-wide permission; callers still enforce read access and lifecycle."""

    actor_id = canonical_actor_id(actor)
    if not actor_id:
        return False
    try:
        principal = actor_principal(actor_id)
    except ValueError:
        return False
    if principal.kind == "user":
        return get_portal_access_store().is_active(actor_id)
    return principal.kind == "resident" or (principal.kind == "service" and principal.id == "portal")


def resident_visible_to_actor(record: dict[str, Any], actor: str) -> bool:
    return can_manage_resident(record, actor, operation="read")


def readable_records(
    records: Iterable[dict[str, Any]], actor: str, *, limit: int | None = None,
) -> list[dict[str, Any]]:
    """Apply the Resident read rule to already loaded rows in order.

    Only the actor check is common to the batch. Personal access still uses
    the current instruction slot, and GetResident sees each full argument set.
    Consume at most the remaining page size so search can resume the iterator.
    """
    from management_portal import permission_system

    source = iter(records)
    result = []
    while limit is None or len(result) < limit:
        size = 500 if limit is None else min(500, limit - len(result))
        batch = list(islice(source, size))
        if not batch or not actor_can_manage_residents(actor):
            break
        candidates = [row for row in batch if personal_access_reaches(row, actor, "read")]
        decisions = permission_system.allows_calls(actor, "GetResident", [
            {"resident_id": row.get("resident_id")} for row in candidates
        ])
        result.extend(row for row, allowed in zip(candidates, decisions, strict=True) if allowed)
    return result


def ensure_resident_visible_to_actor(record: dict[str, Any], actor: str) -> None:
    if not resident_visible_to_actor(record, actor):
        raise KeyError("resident not found")


@resident_lineage.access_snapshot_scope()
def filter_visible_resident_ids(
    resident_ids: list[str], actor: str = "", service_actor: str = "",
) -> dict[str, Any]:
    """Project visible identities for a trusted internal directory consumer."""

    records = visible_resident_records(resident_ids, actor, service_actor)
    return {"schema": "tfi.resident-read-access-projection",
            "resident_ids": [record["resident_id"] for record in records]}


@resident_lineage.access_snapshot_scope()
def visible_resident_records(
    resident_ids: list[str], actor: str = "", service_actor: str = "",
) -> list[dict[str, Any]]:
    """Return the checked canonical records for this read, in request order."""

    if not get_portal_access_store().is_service_actor(canonical_actor_id(service_actor)):
        raise PermissionError("Resident read-access projection requires a service actor")
    actor_id = canonical_actor_id(actor)
    requested = list(dict.fromkeys(
        str(resident_id or "").strip()
        for resident_id in resident_ids
        if str(resident_id or "").strip()
    ))
    return [
        record
        for start in range(0, len(requested), 500)
        for record in _visible_batch(requested[start:start + 500], actor_id)
    ]


def _visible_batch(requested: list[str], actor_id: str) -> list[dict[str, Any]]:
    records_by_id = {
        str(record.get("resident_id") or "").strip(): record
        for record in resident_catalog.get_catalog().get_identity_records(requested)
    }
    lineage_ids = list(dict.fromkeys(
        str(record.get("lineage_id") or "").strip()
        for record in records_by_id.values()
        if str(record.get("lineage_id") or "").strip()
    ))
    visible_lineage_ids = {
        str(record.get("lineage_id") or "").strip()
        for record in resident_lineage_host_port.actor_lineage_access_records(actor_id, lineage_ids)
    }
    visible = set()
    private = []
    for resident_id in requested:
        record = records_by_id.get(resident_id)
        if record is None or not resident_catalog.registration_ready(record):
            continue
        # A move changes membership, not personal ownership. A readable
        # destination cannot authorize state or controls on a private member.
        if record.get("personal_owner_id"):
            private.append(record)
        elif str(record.get("lineage_id") or "").strip() in visible_lineage_ids:
            visible.add(resident_id)
    visible.update(row["resident_id"] for row in readable_records(private, actor_id))
    return [records_by_id[rid] for rid in requested if rid in visible]


def can_manage(
    record: dict,
    actor: str,
) -> bool:
    """Whether this identity may change the Resident; see ``resident_access.can_manage_resident``."""
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        return False
    return can_manage_resident(record, actor_id)


def has_resident_workspace_authority(
    record: dict[str, Any],
    actor: str,
    resident: dict[str, Any] | None = None,
) -> bool:
    """Return authority for one exact Resident workspace."""

    return can_manage_resident(resident or record, actor)


def is_active_actor(actor: str) -> bool:
    """Any identity whose Portal account is not disabled: Users, Residents and Portal services."""

    return get_portal_access_store().is_active(canonical_actor_id(actor))
