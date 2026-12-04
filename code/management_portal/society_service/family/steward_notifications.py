"""Steward notifications for Family facades."""
from __future__ import annotations

import hashlib
from typing import Any, Mapping

from management_common.actor_identity import canonical_actor_id
from management_common.operation.identity import operation_identity_scope
from management_common.principal.principal_core import OperationIdentity

from ..domain_ports import resident_domain_port
from ..resident import conversation_stream as resident_conversation_stream
from ..resident import lineage as resident_lineage
from ..resident import record_domain as resident_record_domain
from ..state_store import get_lineage_data_store
from . import familize as family_familize
from .message_facts import text_parts
from .roster import family_steward_id
from .tasks import TASKS, render


def info_forward_message_id(facade_id: str, info_message_id: str) -> str:
    """The steward's copy of one facade info; forwarding it again changes nothing."""

    digest = hashlib.sha256(f"family-info\0{facade_id}\0{info_message_id}".encode("utf-8")).hexdigest()
    return "msg_" + digest[:32]


def tell_steward(facade_id: str, steward_id: str, initiated_by: str, content: str, **options: Any) -> dict[str, Any]:
    """Send a Family-internal note to the steward as the facade (decision_44cf587c1721).

    The Family shows the outside one identity, so whatever causes a note - a
    user's Familize, an info sent to the facade, a member deleted -
    the steward hears it from the facade.  Whoever caused it is recorded only
    as the initiator, so the steward never becomes one of that user's
    conversations.
    """

    if not options.pop("_family_rendered", False):
        record = resident_record_domain.find_resident(steward_id)
        trigger = options.pop("task_trigger", None)
        if trigger not in TASKS or TASKS[trigger][1] != "steward":
            raise ValueError("投递给 Steward 必须明确 task_trigger 职责")
        facts = options.pop("task_facts", {"change": content})
        if record and (record.get("family") or {}).get("role") == "steward":
            content = render(record, trigger, facts)
    sender = facade_id or initiated_by
    identity = OperationIdentity.for_actor(sender, initiated_by=initiated_by or sender)
    with operation_identity_scope(identity):
        from ..followup_tasks import send_notice_once
        return send_notice_once(steward_id, sender, options.get("message_id"), lambda:
                                resident_domain_port.deliver_resident_message_content(steward_id, sender, content, **options))


def forward_info(facade: Mapping[str, Any], message: Mapping[str, Any], actor: str) -> dict[str, Any] | None:
    """Hand an info message the facade received to the Family's steward (decision_44cf587c1721).

    Whom an info concerns depends on what it says, not on which member the
    next request goes to, so the steward gets it at once and decides which
    members need it.  Like every internal note it comes from the facade; the
    original sender is named in its context.  The facade keeps showing it like
    any Resident shows an info: with the next request.
    """

    steward_id = family_steward_id(facade)
    facade_id = str(facade.get("resident_id") or "")
    info_id = str(message.get("message_id") or "")
    text = "\n".join(filter(None, text_parts(message))).strip()
    if not steward_id or not facade_id or not info_id or not text:
        return None
    forward_id = info_forward_message_id(facade_id, info_id)
    try:
        return tell_steward(
            facade_id,
            steward_id,
            actor,
            text,
            message_id=forward_id,
            task_trigger="info_forward",
            task_facts={"info_message_id":info_id,"sender":actor,"content":text},
            runtime_context=(
                f"这是 {actor} 发给 Family 门面 {facade_id} 的 info 消息（背景更新），门面已把它转给你。"
                "按背景转达职责判断哪些成员需要此告知，仅向相关成员定向转告；不广播，不回复原发送者。"
            ),
            business_ref=f"{facade_id}/info/{info_id}",
            channel=(message.get("origin", {}).get("channel") or {}).get("kind", ""),
        )
    except ValueError:
        # Forwarded already, before notes came from the facade: the copy stays as it is.
        if resident_conversation_stream.get_repository().message(steward_id, forward_id):
            return None
        raise


def announce_member_retitle(resident_id: str, previous: str, title: str, actor: str, *, family_id="", message_id="") -> bool:
    """A member's new title names the work it gets from now on; its steward writes that down.

    The Router ranks a member's title above what its summary says it has
    done, so renaming a member is how an owner assigns it a duty.  The
    steward hears the rename from the facade and brings the routing guide
    and the memory roster in line; its own renames need no note to itself.
    Returns whether the steward was told.
    """

    record = family_familize.find_record(resident_id)
    lineage_id = resident_lineage.lineage_id(record) if record else ""
    if not lineage_id or not title or title == previous:
        return False
    try:
        definition = get_lineage_data_store().lineage_definition(lineage_id)
    except KeyError:
        return False
    renamer_id = canonical_actor_id(actor)
    for block in family_familize.family_blocks(definition):
        if (family_id and block["id"] != family_id) or resident_id not in family_familize.member_ids(block):
            continue
        steward_id = family_familize.role_of(block, "steward")
        if not steward_id or steward_id == renamer_id:
            return False
        renamer = str(family_familize.find_record(renamer_id).get("title") or "") if renamer_id.startswith("resident_") else ""
        tell_steward(family_familize.role_of(block, "facade"), steward_id, actor, (
            f"结构信号：{f'{renamer}（{renamer_id}）' if renamer else renamer_id} 把成员「{previous or resident_id}」"
            f"（{resident_id}）的标题改为「{title}」。成员标题代表明确分工，Router 下次读取当前标题；"
            "请核对受影响成员的职责和协作关系，必要时挂一条下一轮背景更新，不撰写重复的路由指引。"
            + ("owner 改过的标题以 owner 为准，不要改回。" if not renamer_id.startswith("resident_") else "")
        ), task_trigger="organization", **({"message_id": message_id} if message_id else {}))
        return True
    return False
