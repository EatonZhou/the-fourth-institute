"""Family lifecycle handlers delegate to the familize template owner."""
from management_portal.hatg.contracts import InstructionError, invalid
from .common import PLACEMENT_FIELDS, placement
from ..templates import create_family, familize as family


def _family_result(result):
    return {**result, "function_block_id": result["family_id"], "family_id": result["resource_id"]}


def _family_parameters(inv):
    values = dict(inv.argument("parameters") or {})
    for key in ("route_threshold", "review_interval_seconds"):
        value = inv.argument(key)
        if value is not None:
            if key in values and values[key] != value:
                raise ValueError(f"{key} 的两处设置不一致")
            values[key] = value
    return values


def familize(inv):
    lineage_id = inv.argument("lineage_id")
    try:
        canvas = inv.argument("canvas")
        if canvas is not None and any(key in inv.arguments for key in PLACEMENT_FIELDS):
            raise ValueError("canvas 与平铺画布参数不能同时使用")
        return _family_result(create_family(lineage_id, inv.argument("resident_ids") or [], inv.caller,
            scope=inv.argument("scope") or "selection",
            title=inv.argument("title") or "", goal=inv.argument("goal") or "",
            parameters=_family_parameters(inv), resident_settings=inv.argument("resident_settings"),
            placement_request=canvas if canvas is not None else placement(inv, lineage_id)))
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def unfamilize(inv):
    try:
        return _family_result(family.unfamilize(inv.argument("lineage_id"), inv.argument("family_id"), inv.caller,
            successor_id=inv.argument("successor_resident_id") or "", rewire_to=inv.argument("rewire_to_resident_id") or ""))
    except family.FamilyBusy as exc:
        raise InstructionError("instruction.conflict", str(exc), retryable=True) from exc
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def delete_family(inv):
    try:
        return _family_result(family.delete_family(inv.argument("lineage_id"), inv.argument("family_id"), inv.caller))
    except family.FamilyBusy as exc:
        raise InstructionError("instruction.conflict", str(exc), retryable=True) from exc
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def update_family(inv):
    try:
        from ..family import expansion_commands as expansion
        if expansion.ACTIONS.intersection(inv.arguments):
            return _family_result(expansion.apply(inv.arguments, inv.caller))
        return _family_result(family.update_family(inv.argument("lineage_id"), inv.argument("family_id"), inv.caller,
            **{name: inv.argument(name) for name in ("title", "goal", "route_threshold", "review_interval_seconds")},
            add_member_ids=inv.argument("add_member_ids") or [], remove_member_ids=inv.argument("remove_member_ids") or [],
            add_element_ids=inv.argument("add_element_ids") or [], remove_element_ids=inv.argument("remove_element_ids") or []))
    except InstructionError:
        raise
    except ValueError as exc:
        raise invalid(str(exc)) from exc


def check_relay_target(inv):
    from ..relay_domain import check_target
    return check_target(inv.argument("resident_id"), inv.argument("member_id"), inv.caller,
                        message_id=inv.argument("message_id"))


def get_relay_context(inv):
    from ..family.routing_context import read
    return read(inv.argument("resident_id"), inv.argument("message_id"), inv.caller,
                section=inv.argument("section") or "members")


def resolve_relayed_request(inv):
    from ..relay_domain import resolve_request
    return resolve_request(inv.argument("resident_id"), inv.argument("message_id"),
                           inv.argument("review_message_id"), inv.caller, reason=inv.argument("reason"))


HANDLERS = {
    "Familize": familize,
    "Unfamilize": unfamilize,
    "DeleteFamily": delete_family,
    "UpdateFamily": update_family,
    "CheckRelayTarget": check_relay_target,
    "GetRelayContext": get_relay_context,
    "ResolveRelayedRequest": resolve_relayed_request,
}


def get_family_chat_preferences(inv):
    from ..family.chat_preferences import get
    return get(inv.argument('resident_id'), inv.caller)


def update_family_chat_preferences(inv):
    from ..family.chat_preferences import change
    try:
        return change(inv.argument('resident_id'), inv.caller, inv.argument('member_id'),
                      inv.argument('control'), inv.argument('enabled'))
    except ValueError as exc:
        raise invalid(str(exc)) from exc


HANDLERS.update(GetFamilyChatPreferences=get_family_chat_preferences,
                UpdateFamilyChatPreferences=update_family_chat_preferences)
