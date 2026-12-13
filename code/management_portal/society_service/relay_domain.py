"""Facade input routing and relay admission, independent of Family policy."""
from __future__ import annotations

from contextlib import contextmanager

from management_common.actor_identity import same_actor
from management_common.async_questions import answered_set
from management_common.operation.identity import operation_identity_scope
from management_common.principal.principal_core import OperationIdentity
from management_common.resident_handoff_cards import selected_card
from management_portal.hatg.contracts import InstructionError

from . import invariant_locks; from .family import facade as family_facade; from .resident import access as resident_access
from .resident import deferred_restart as resident_deferred_restart
from .resident import conversation_stream as resident_conversation_stream, record_domain as resident_record_domain
from .family.availability import availability_reason
from .domain_ports import resident_domain_port
from .state_store import get_lineage_data_store


def visible_facade(resident_id, actor):
    records = resident_access.visible_resident_records([resident_id], actor, "portal")
    if not records:
        raise PermissionError("无权读取此门面")
    facade = records[0]
    if not family_facade.is_facade(facade):
        raise ValueError("resident_id 必须为门面")
    return facade


def check_target(resident_id, member_id, actor, *, message_id=None):
    """Read the target's intake without changing either."""
    facade = visible_facade(resident_id, actor)
    with family_facade.membership_projection([resident_id]):
        if not family_facade.is_relay_target(facade, member_id):
            result = _readiness("unavailable", "not_member")
            # Only the facade can resolve a Router nomination. Never expose
            # membership to other viewers or redirect an addressed input.
            if not message_id and same_actor(actor, resident_id):
                via = family_facade.nested_relay_facade(resident_id, member_id)
                if via:
                    result["via_facade_id"] = via
            return result
        message = (resident_conversation_stream.get_repository().message(resident_id, message_id)
                   if message_id else None)
        return target_status(facade, member_id, message=message)


def target_status(facade, member_id, *, message=None):
    """Check a target for a facade whose caller or admission is already verified."""
    if not family_facade.is_relay_target(facade, member_id):
        raise ValueError("所选 Resident 不在门面转交成员中")
    member = resident_record_domain.find_resident_for_admission(member_id)
    reason, _, _ = availability_reason(member, operating_role=family_facade.is_operating_role(member))
    quota_wait = False
    if reason == "intake_closed" and message and member:
        from .resident.intake_reason import close_reason
        from .family.routing_policy import is_solo_target

        quota_wait = (close_reason(member.get("intake_transition_id")) == "quota_threshold"
                      and is_solo_target(facade, message, member_id))
    if member and (resident_deferred_restart.pending(member) or resident_record_domain.lifecycle_operations().pending(member_id)):
        return _readiness("unavailable", "quota_threshold" if quota_wait else "lifecycle_pending")
    if quota_wait:
        # A closed quota gate prevents execution but permits durable queue admission.
        return _readiness("ready", "quota_threshold")
    if reason:
        return _readiness("unavailable", reason)
    if family_facade.is_facade(member):
        return _readiness("ready", "facade")
    return _readiness("ready", "")


def _readiness(status, reason):
    return {"status": status, "reason": reason}


def relay_message(resident_id, message_id, member_id, actor, *, notice=False,
                  continue_previous=False, reason=""):
    """Transfer an already stored request or keep it as a notice."""
    if notice and (member_id or continue_previous):
        raise ValueError("notice 不和 member_id 或 continue_previous 同用")
    if not message_id:
        raise ValueError("转交要求门面的原 message_id")
    with invariant_locks.family_reassignment_lock(resident_id, message_id) as owned:
        if not owned:
            raise InstructionError("instruction.in_progress", "门面请求正在转交", retryable=True)
        if notice:
            return family_facade.keep_notice(resident_id, message_id, actor, reason)
        if not member_id:
            raise ValueError("转交要求 member_id")
        return _relay_owned(
            resident_id, message_id, member_id, actor, continue_previous=continue_previous, reason=reason,
        )


def reconcile_relay(resident_id, message_id, member_id, actor):
    with invariant_locks.family_reassignment_lock(resident_id, message_id) as owned:
        if not owned:
            return None
        return _relay_owned(resident_id, message_id, member_id, actor,
                            continue_previous=False, reason="", reconcile_only=True)


def _relay_owned(resident_id, message_id, member_id, actor, *, continue_previous, reason, reconcile_only=False):
    from .family import chat_preferences as family_chat_preferences, continuation as family_continuation; from . import outward_messages
    from .resident import intake_admission as resident_intake_admission, message_contract as resident_message_contract, protocol as resident_protocol

    facade = resident_record_domain.find_resident_for_admission(resident_id)
    if not family_facade.is_facade(facade):
        raise ValueError("目标必须是门面")
    source = (resident_id, message_id)
    mark = family_facade.relay_mark(*source)
    if family_facade.validate_relay(mark, actor) != source:
        raise ValueError("门面已取消，不能转交")
    repository = resident_conversation_stream.get_repository()
    message = repository.message(*source)
    if message is None or message.get("role") != "user":
        raise KeyError("门面原请求不存在")
    current = repository.input_state(*source)["state"]
    if current == "cancelled":
        return {"status": "withdrawn", "member_id": member_id}
    link = family_facade.relay_links(facade, [message_id]).get(message_id)
    if link:
        if link["resident_id"] != member_id:
            raise ValueError("该门面请求已有其他承接成员")
        if current == "queued" and not link.get("archive"):
            family_facade.complete_relay(source, member_id, link["message_id"])
        return {"status": "relayed", "member_id": member_id, "message_id": link["message_id"]}
    if current != "queued" or family_facade.kept_notice(facade, message_id):
        raise ValueError("只能转交尚未承接的排队请求")
    if not family_facade.is_relay_target(facade, member_id):
        raise ValueError("所选 Resident 不在门面转交成员中")
    delivered_id = message_id if answered_set(message) or selected_card(message) else (
        resident_message_contract.derived_message_identity("family-relay", resident_id, message_id, member_id)
    )
    author = str(message["author_id"])
    envelope = {"role": "user", "message_id": delivered_id, "content_parts": message["content_parts"]}
    ledger = get_lineage_data_store().family_relays
    lineage_id = facade["lineage_id"]
    pending = (ledger.get(lineage_id, resident_id, messages=[message_id]).get("pending_deliveries") or {}).get(message_id)
    if pending and pending["member_id"] != member_id:
        raise ValueError("原请求已有待确认的转交目标，请按原目标重试")
    initiator = pending["initiated_by"] if pending else actor
    with operation_identity_scope(OperationIdentity.for_actor(author, initiated_by=initiator)):
        candidate = resident_domain_port.preflight_resident_input(member_id, author, envelope, business_ref=mark)
        if reconcile_only:
            stored = repository.message(member_id, delivered_id)
            if (not stored or repository.message_business_ref(member_id, delivered_id) != mark
                    or stored.get("author_id") != author or stored.get("content_parts") != message["content_parts"]):
                return None
        if not resident_domain_port.existing_resident_delivery(member_id, candidate):
            if reconcile_only:
                return None
            if pending:
                # A lost reply can leave an accepted input without a visible projection.
                # Only its exact committed member copy may settle the existing intent.
                raise InstructionError("instruction.in_progress", "已有转交意图，正在等待成员受理事实", retryable=True)
            if answered_set(message):
                from .resident.questions import prepare_question_answer
                target = resident_record_domain.find_resident_for_admission(member_id)
                prepare_question_answer(member_id, envelope, repository, relay_source=source,
                                        facade=target if family_facade.is_facade(target) else None)
            family_chat_preferences.validate_target(facade, message, member_id)
            family_continuation.decide(facade, message, continue_previous)
            with ledger.transaction(lineage_id, resident_id, messages=[message_id]) as state:
                state.setdefault("pending_deliveries", {}).setdefault(message_id, {
                    "member_id": member_id, "message_id": delivered_id,
                    "initiated_by": actor, "reason": str(reason or "").strip(),
                })

            @contextmanager
            def guard():
                if not family_facade.is_relay_target(facade, member_id):
                    raise ValueError("目标已不在门面转交成员中")
                yield

            try:
                with resident_intake_admission.bind(member_id, delivered_id, guard, lambda _: None):
                    result = outward_messages.deliver_to_resident(
                        {"resident_id": member_id, "message": envelope,
                         "activation_policy": "enqueue_and_trigger"}, author,
                        delivery_context=resident_protocol.ResidentDeliveryContext(
                            lineage_id=lineage_id, business_ref=mark,
                        ),
                    )
            except Exception as exc:
                if getattr(exc, "commit_state", None) == "not_committed":
                    with ledger.transaction(lineage_id, resident_id, messages=[message_id]) as state:
                        state["pending_deliveries"].pop(message_id, None)
                raise
            delivered_id = str(result.get("message_id") or delivered_id)
    family_facade.complete_relay(source, member_id, delivered_id)
    if repository.input_state(*source)["state"] == "cancelled":
        return {"status": "withdrawn", "member_id": member_id}
    return {"status": "relayed", "member_id": member_id, "message_id": delivered_id}


def requeue_failed(resident_id, message_id, actor):
    """Reopen the existing routing input; the Conversation owns its envelope."""
    from .lineage import message_events as lineage_message_events
    from .resident.mailbox import MailboxConflict

    repository = resident_conversation_stream.get_repository()
    with resident_record_domain.state_lock(resident_id), invariant_locks.resident_conversation_lock(resident_id):
        facade = resident_record_domain.find_resident_for_admission(resident_id)
        if not family_facade.is_facade(facade):
            raise ValueError("目标必须是门面")
        if not resident_access.can_manage(facade, actor):
            raise PermissionError("只有门面管理者可以重开失败的路由")
        message = repository.message(resident_id, message_id)
        if not message or message.get("role") != "user":
            raise KeyError("门面原请求不存在")
        state = repository.input_state(resident_id, message_id)
        if state["state"] == "cancelled":
            raise MailboxConflict("原请求已经取消，不能放回路由队列")
        link = family_facade.relay_links(facade, [message_id]).get(message_id)
        if link or state["state"] != "failed":
            return {
                "resident_id": resident_id, "message_id": message_id,
                "status": "relayed" if link else state["state"], "input_state": state,
            }
        state = repository.reopen_input(resident_id, message_id, routing_retry=True)
    lineage_message_events.wake_watchers(facade)
    return {
        "resident_id": resident_id, "message_id": message_id,
        "status": state["state"], "input_state": state, "requeued": True,
    }


def resolve_request(resident_id, message_id, review_message_id, actor, *, reason):
    """Keep the failed receipt and attach a verified completed review."""
    from .relay_review_resolution import resolve

    return resolve(resident_id, message_id, review_message_id, actor, reason=reason)
