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

    if (instruction != "RelayRequest" or event is None or event.type != "resident.message_received"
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
    if (not is_facade(facade)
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


def bind_router_request(lineage, effect_id, script, inputs, caller, *, delivery_started=False):
    """Supply only the generated Router with the original, never a public Event payload."""
    from . import definition
    from .relay_reference import MAX_RELAY_HOPS

    event = inputs["event"]
    payload = event.get("payload") or {}
    if (script != definition.FAMILY_ROUTER_SCRIPT or payload.get("direct_member_id")
            or int(payload.get("relay_depth") or 0) >= MAX_RELAY_HOPS):
        return
    block = family_familize.component_family(lineage, effect_id)
    facade = payload.get("resident_id")
    mid = payload.get("message_id")
    arguments = inputs["arguments"]
    if (not block or not facade or not mid or event.get("type") != "resident.message_received"
            or event.get("subject_resident_id") != facade or family_familize.role_of(block, "facade") != facade
            or not arguments.get("router") or arguments["router"] != family_familize.role_of(block, "router")
            or not any(e["id"] == effect_id and e.get("key") == "router"
                       for e in definition.family_elements(lineage, block))):
        raise PermissionError("Family Router 与门面到达事件不匹配")
    repository = resident_conversation_stream.get_repository()
    message = repository.message(facade, mid)
    if not message or message.get("role") != "user" or message.get("author_id") != payload.get("author_id"):
        raise ValueError("门面原请求与到达事件不匹配")
    # Same actor binding as the generated GetRelayContext call. Keep the
    # request private to this invocation and recheck withdrawal on recovery.
    actor = facade if same_actor(message["author_id"], caller) else caller
    current = resident_record_domain.resolve_resident_admission_target(facade, actor, require_visible=True).record
    role = current.get("family") or {}
    if (current.get("lineage_id") != lineage["lineage_id"] or role.get("role") != "facade"
            or role.get("family_id") != block["id"]):
        raise PermissionError("门面所属 Family 已改变")
    # An admitted call must recover its original receipt even if the facade
    # has since been stopped. An unopened delivery honours withdrawal.
    state = "queued" if delivery_started else repository.input_status(facade, mid)["state"]
    arguments["arrival_request"] = {
        "author_id": message["author_id"], "content_parts": message["content_parts"],
        "quote": message.get("quote"), "input_state": {"state": state},
    }
