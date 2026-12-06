"""Human contacts for Family work; independent of permissions."""
from __future__ import annotations

from typing import Any, Mapping

from management_common.principal.principal_core import actor_principal


def recipients(record: Mapping[str, Any], *, message: Mapping[str, Any] | None = None,
               creator_only: bool = False) -> list[str]:
    """Use this work's human initiator, otherwise its actual human familizer."""
    from ..resident.work_origin import human_initiator
    from ..state_store import get_lineage_data_store
    if not creator_only:
        human = human_initiator(str(record["resident_id"]), message=message)
        if human:
            return [human]
    family_id = ((record or {}).get("family") or {}).get("family_id")
    if not family_id:
        return []
    with get_lineage_data_store().database.read() as connection:
        family = connection.execute("SELECT human_familizer_id FROM families WHERE family_id=%s", (family_id,)).fetchone()
    human = str(family['human_familizer_id']) if family else ''
    return [human] if human else []


def recovery_contact(family, lineage):
    """Use the recorded human who owns this escalation."""
    if creator := family.get("human_familizer_id"):
        return creator
    creator = lineage.get("created_by")
    return creator if creator and actor_principal(creator).kind == "user" else ""


def recovery_recipients(record, message):
    """Resolve a human contact for one failed input, preserving the original work."""
    from ..domain_ports import resident_lineage_host_port
    from ..resident.work_origin import human_initiator
    from management_portal.permission_system.categories import accounts

    contacts = recipients(record, message=message, creator_only=True)
    if contacts:
        return contacts
    lineage = resident_lineage_host_port.lineage_access_projection(record["lineage_id"])
    if creator := recovery_contact({}, lineage):
        return [creator]
    if message and (initiator := human_initiator(record["resident_id"], message=message)):
        return [initiator]
    users = accounts().snapshot(read_only=True)["users"]
    return sorted(name for name, user in users.items()
                  if user.get("category") == "portal_admin" and user.get("status") == "active")
