"""Relay protocol for Family facades."""
from __future__ import annotations

from typing import Any, Mapping

from management_common.actor_identity import canonical_actor_id, same_actor
from management_common.clock import utc_now_iso

from ..domain_ports import resident_domain_port
from .. import invariant_locks
from ..resident import access as resident_access
from ..resident import conversation_stream as resident_conversation_stream
from ..resident import lineage as resident_lineage
from ..resident import record_domain as resident_record_domain
from ..state_store import get_lineage_data_store
from . import recovery as family_recovery
from .relay_ledger import pending_relay_copy, record_relay_link, relay_links, relay_source_of
from .relay_marks import parse_relay_mark, relay_mark
from .relay_reference import MAX_RELAY_HOPS
from .roster import (
    facade_configuration,
    is_facade,
    is_own_steward,
    is_relay_target,
    speaks_for,
)


def validate_relay(business_ref: object, actor: str) -> tuple[str, str] | None:
    """The facade message a delivery relays, checked before the delivery is accepted.

    Only the facade message's sender, its own steward, the facade itself (the Family Router
    runs as the Lineage runtime principal, which is the facade once a leader
    member is familized) or the facade's owner may relay it, so a relay never
    closes someone else's message.  Marks that do not point at a
    facade message are ordinary business references.
    """

    source = parse_relay_mark(business_ref)
    if source is None:
        return None
    facade = resident_record_domain.find_resident_for_admission(source[0])
    if not is_facade(facade):
        return None
    message = resident_conversation_stream.get_repository().message(source[0], source[1])
    if message is None:
        raise KeyError("门面中没有这条消息")
    actor_id = canonical_actor_id(actor)
    if not (
        same_actor(message.get("author_id"), actor_id)
        or same_actor(source[0], actor_id)
        or is_own_steward(facade, actor_id)
        or resident_access.can_manage(facade, actor_id)
    ):
        raise PermissionError("只有门面消息的发送者、本 Family Steward、门面自身或能管理门面的身份可以转交这条消息")
    return source


def relay_delegates(source: tuple[str, str] | None, member_id: str) -> bool:
    """A checked relay authorizes delivery to a member of the same Family (门面委托授权).

    Organization requests and answers to its messages can go to the own steward.
    """

    if source is None:
        return False
    facade = resident_record_domain.find_resident_for_admission(source[0])
    if not facade:
        return False
    return is_relay_target(facade, member_id)


def relay_sender(source: tuple[str, str] | None, message: Mapping[str, Any] | None) -> str:
    """The sender whose access a relay's attachments and references are read with; empty if none.

    A message sent to the facade may carry images, files and references like a
    message to any Resident; the facade checks the sender's right to each when
    it arrives.  The member reads them as if the sender had sent the message
    to it directly, but only when the relay carries the facade message
    unchanged: a relay that adds or alters anything is read with the
    relaying actor's own access.  Another Family's message is its member's,
    sent as that Family's facade: it arrived checked with the member's
    access, and is read with it again.
    """

    if source is None or not isinstance(message, Mapping):
        return ""
    stored = resident_conversation_stream.get_repository().message(source[0], source[1])
    if stored is None or message.get("content_parts") != stored.get("content_parts"):
        return ""
    # Each relay records its real initiator, not the original uploader. Recover
    # attachment authority through the existing two-way relay links instead of
    # treating the current router as that uploader. Every copy must still have
    # its exact original author/content and belong to its parent's Family.
    repository = resident_conversation_stream.get_repository()
    current = source
    seen = set()
    while True:
        if current in seen or len(seen) >= MAX_RELAY_HOPS:
            raise PermissionError("Family 附件转交来源循环或超出层级")
        seen.add(current)
        if repository.input_state(*current).get("state") == "cancelled":
            raise PermissionError("Family 附件转交来源已撤回")
        mark = parse_relay_mark(repository.message_business_ref(*current))
        if mark is None:
            break
        parent = relay_source_of(*current)
        if parent is None:
            # A steward can author a new assignment and use the outer request
            # as its business reference. Only a verified copy can carry the
            # outer author's authority. A separately signed assignment keeps
            # its own sender, even when the referenced request went elsewhere.
            origin = stored.get("origin") or {}
            sender = origin.get("sender") or {}
            initiator = origin.get("initiated_by") or sender
            upstream = repository.message(*mark)
            if (sender == initiator and sender.get("id") == stored.get("author_id")
                    and upstream):
                if upstream.get("author_id") != stored.get("author_id"):
                    break
                # A directly signed follow-up may cite the same author's
                # earlier request at this facade. It carries its own authority.
                if (mark[0] == current[0] and mark != current
                        and origin.get("initiated_by") == sender):
                    if repository.input_state(*mark).get("state") == "cancelled":
                        raise PermissionError("Family 附件转交来源已撤回")
                    break
        if parent != mark or not relay_delegates(parent, current[0]):
            raise PermissionError("Family 附件转交来源关联已失效")
        original = repository.message(*parent)
        if (original is None or original.get("author_id") != stored.get("author_id")
                or original.get("content_parts") != stored.get("content_parts")):
            raise PermissionError("Family 附件转交来源原文已变化或不存在")
        current, stored = parent, original
    author = str(stored.get("author_id") or "")
    origin = stored.get("origin") if isinstance(stored.get("origin"), Mapping) else {}
    initiator = origin.get("initiated_by") if isinstance(origin.get("initiated_by"), Mapping) else {}
    member = str(initiator.get("id") or "") if initiator.get("kind") == "resident" else ""
    if member and member != author:
        if speaks_for(author, member):
            return member
    return author


def complete_relay(source: tuple[str, str], member_id: str, member_message_id: str) -> None:
    """Close the facade message and remember which member message carries it; repeatable."""

    if invariant_locks.effects_deferred():
        from .. import followup_tasks
        task = get_lineage_data_store().database.write(lambda c: followup_tasks.stage(
            c, "relay", [*source, member_id, member_message_id], source=source,
            member_id=member_id, member_message_id=member_message_id))
        followup_tasks.wake(task)
        return
    _complete_relay(source, member_id, member_message_id)


def _complete_relay(source: tuple[str, str], member_id: str, member_message_id: str) -> None:

    facade_id, facade_message_id = source
    facade = resident_record_domain.find_resident(facade_id)
    if not facade:
        return
    repository = resident_conversation_stream.get_repository()
    with (resident_record_domain.state_lock(facade_id, transactional=True), invariant_locks.resident_conversation_lock(facade_id),
          get_lineage_data_store().database.transaction()):
        current = repository.input_state(facade_id, facade_message_id).get("state")
        if current == "queued":
            link = relay_links(facade, [facade_message_id]).get(facade_message_id)
            if link and (link["resident_id"], link["message_id"]) != (member_id, member_message_id):
                return
            record_relay_link(facade, facade_message_id, member_id, member_message_id)
            show_request(facade_id, facade_message_id)
            repository.set_input_state(facade_id, facade_message_id, "completed")
            if facade_configuration(facade):
                family_recovery.relay_completed(facade, facade_message_id)
    if current == "cancelled":
        # A withdrawal wins admission; cancel the accepted copy outside the review transaction.
        message = repository.message(facade_id, facade_message_id)
        resident_domain_port.cancel_resident_input(member_id, str(message["author_id"]), member_message_id)


KEPT_NOTICE_LIMIT = 20


def keep_notice(facade_id: str, message_id: str, actor: str, reason: str = "") -> dict[str, Any]:
    """Keep a facade message that asks nobody to act: a result report or a plain notice.

    The Router judges that the sender only tells the Family something, such
    as a delivery with its own reply path, so no member gets it: the facade
    closes it like a relayed request, without any member's input, quota
    review or turn.  The facade Conversation shows it and the latest
    notices are a source of the facade summary, so members find it there
    when they need it. An unrouted failure can be kept without reopening
    the input or replacing its failure receipt. Keeping it again is safe.
    """

    facade = resident_record_domain.find_resident(facade_id)
    if not is_facade(facade):
        raise ValueError("目标必须是门面")
    validate_relay(relay_mark(facade_id, message_id), actor)
    repository = resident_conversation_stream.get_repository()
    message = repository.message(facade_id, message_id)
    if not message:
        raise KeyError("门面消息不存在")
    store = get_lineage_data_store()
    lineage_id = resident_lineage.lineage_id(facade)
    with resident_record_domain.state_lock(facade_id):
        current = repository.input_state(facade_id, message_id).get("state")
        if current == "cancelled":
            return {"status": "withdrawn", "message_id": message_id}
        if message_id in relay_links(facade, [message_id]):
            raise ValueError("该门面请求已经转交成员")
        if pending_relay_copy(facade, message_id):
            raise ValueError("成员已有转交副本，请先核对原转交回执")
        with store.family_relays.transaction(lineage_id, facade_id, sections=["notices"]) as state:
            notices = state.setdefault("notices", {})
            if current not in {"queued", "failed"} and message_id not in notices:
                raise ValueError("门面请求已结束或正在执行，不能作为告知收下")
            if message_id not in notices:
                notices[message_id] = {"author_id": str(message.get("author_id") or ""),
                                       "kept_at": utc_now_iso(), "reason": str(reason or "").strip()[:300]}
                for stale in sorted(notices, key=lambda key: str(notices[key].get("kept_at") or ""))[:-KEPT_NOTICE_LIMIT]:
                    notices.pop(stale)
        if current in {"queued", "failed"}:
            show_request(facade_id, message_id)
        if current == "queued":
            repository.set_input_state(facade_id, message_id, "completed")
    if current == "queued" and facade_configuration(facade):
        family_recovery.relay_completed(facade, message_id)
    return {"status": "kept", "message_id": message_id}


def show_request(facade_id: str, message_id: str) -> None:
    """Put a facade request in the facade Conversation; repeatable.

    A request shows when it arrives, while the Router still chooses a member;
    a request accepted before this rule shows when it is relayed.
    """

    repository = resident_conversation_stream.get_repository()
    message = repository.message(facade_id, message_id)
    if message is None or message.get("activated_at"):
        return
    # The public message leaves out business_ref; a nested facade's message
    # carries the outer relay mark, and the stored message must not change.
    business_ref = repository.message_business_ref(facade_id, message_id)
    if business_ref:
        message = {**message, "business_ref": business_ref}
    repository.commit_user_message(facade_id, message, activated_at=utc_now_iso())


def withdraw_request(facade: Mapping[str, Any], message_id: str, actor: str, *, manager: bool) -> None:
    """Withdraw a facade request no member has yet: being routed, waiting for members or for its quota review.

    Its sender or a facade owner withdraws it; the Router's later choice then
    relays nothing (relay_domain.relay_message reports it withdrawn).
    """

    facade_id = resident_lineage.resident_id(facade)
    repository = resident_conversation_stream.get_repository()
    with resident_record_domain.state_lock(facade_id):
        message = repository.message(facade_id, message_id)
        if not message or message.get("role") != "user":
            raise KeyError("queue item not found")
        if message_id in relay_links(facade, [message_id]):
            raise ValueError("这条请求已经交给成员，请刷新后在成员处撤回或停止")
        if str(repository.input_state(facade_id, message_id).get("state") or "") != "queued":
            raise ValueError("这条请求已经结束，不能再撤回")
        if not (manager or same_actor(message.get("author_id"), actor)):
            raise PermissionError("只有能管理门面的身份或这条请求的发送者可以撤回")
        repository.set_input_state(facade_id, message_id, "cancelled", updated_at=utc_now_iso())
        family_recovery.relay_completed(facade, message_id)
