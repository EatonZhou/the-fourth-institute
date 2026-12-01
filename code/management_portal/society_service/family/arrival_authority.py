"""Arrival authority for Family facades."""
from __future__ import annotations

from management_common.actor_identity import same_actor

from ..resident import conversation_stream as resident_conversation_stream
from ..resident import record_domain as resident_record_domain
from . import familize as family_familize
from .roster import is_facade
from .routing_policy import direct_member


def facade_for_arrival_call(lineage, component_id, instruction, arguments, event, caller, *, lineage_id):
    """Only the generated Router may route its verified arrival as its facade.

    The capability covers one unchanged delivery with an already addressed
    route. The relay owner checks cancellation, current targets and the
    original author's attachment grants.
    """

    if (instruction not in {"RelayMessage", "RelayRequest"} or event is None or event.type != "resident.message_received"
            or set(arguments) != {"resident_id", "message_id", "member_id"}):
        return ""
    message_id = arguments["message_id"]
    block = family_familize.component_family(lineage, component_id)
    if not block or not any(e["id"] == component_id and e.get("key") == "router"
                            for e in block.get("elements") or []):
        return ""
    facade_id = family_familize.role_of(block, "facade")
    payload = event.payload
    if (event.subject_resident_id != facade_id or payload.get("resident_id") != facade_id
            or arguments.get("resident_id") != facade_id
            or message_id != payload.get("message_id")):
        return ""
    facade = resident_record_domain.find_resident(facade_id)
    if (not is_facade(facade) or facade.get("deleted_at")
            or facade.get("lineage_id") != lineage_id
            or facade["family"]["family_id"] != block["id"]):
        return ""
    repository = resident_conversation_stream.get_repository()
    message = repository.message(facade_id, message_id)
    if (not message or message.get("role") != "user"
            or not same_actor(message.get("author_id"), caller)):
        return ""
    direct = direct_member(facade, message)
    return facade_id if direct and direct == arguments["member_id"] == payload.get("direct_member_id") else ""
