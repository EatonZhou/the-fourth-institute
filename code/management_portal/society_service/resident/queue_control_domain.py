"""Resident domain responsibilities: queue control.

What a user does to queued input: reorder, join the running turn, clear,
cancel, merge into one Mailbox group and split a group back."""
from __future__ import annotations
import copy
from typing import Any, Iterable
from management_common.terminal_status import TERMINAL_STATUSES
from management_common.actor_identity import canonical_actor_id
from ..family import facade as family_facade; from .. import invariant_locks; from . import access as resident_access, conversation_stream as resident_conversation_stream, domain_common as resident_domain_common, execution_domain as resident_execution_domain, execution_work as resident_execution_work, held_infos as resident_held_infos, input_queue_domain as resident_input_queue_domain, lifecycle_domain as resident_lifecycle_domain, mailbox as resident_mailbox, record_domain as resident_record_domain
from .message_contract import message_identity


def cancel_reassignment_input(facade_id: str, request_id: str, holder_id: str, holder_message_id: str, actor: str) -> dict:
    """Withdraw only the exact copy reserved by an authorized Family handoff.

    This narrow internal authority does not grant visibility into a member.
    A persisted intent, its current holder and the accepted copy's business
    reference must all bind the input back to the same original request.
    """
    from ..state_store import get_lineage_data_store
    facade = resident_record_domain.find_resident_for_admission(facade_id)
    if not family_facade.is_facade(facade):
        raise PermissionError("撤回改派需要真实 Family 门面")
    mark = family_facade.relay_mark(facade_id, request_id)
    if family_facade.validate_relay(mark, actor) != (facade_id, request_id):
        raise PermissionError("撤回改派没有原请求授权")
    repository = resident_conversation_stream.get_repository()
    original = repository.message(facade_id, request_id)
    state = get_lineage_data_store().family_relays.get(facade["lineage_id"], facade_id, messages=[request_id])
    entries = (state.get("reassignments") or {}).get(request_id) or []
    if not entries or not original or original.get("role") != "user":
        raise PermissionError("这条请求没有改派意图")
    intent = entries[-1]
    old, new = intent["previous"], intent["link"]
    candidate = (holder_id, holder_message_id)
    previous = candidate == (old["resident_id"], old["message_id"])
    withdrawing = intent["status"] == "withdrawn"
    from management_portal import permission_system
    operation = "RelayMessage" if intent.get("legacy_relay", True) else "ReassignRequest"
    if not permission_system.allows(actor, "CancelInput" if withdrawing else operation,
                                   {"resident_id": facade_id, "message_id": request_id}):
        raise PermissionError("没有门面原请求的改派或取消权限")
    if (intent["author"] != original.get("author_id")
            or (not previous and (not withdrawing or candidate != (new["resident_id"], new["message_id"])))
            or (state.get("links") or {}).get(request_id) not in (old, new)):
        raise PermissionError("改派撤回的原请求或副本绑定不符")
    # Nested facades keep completed routing receipts while their leaf still
    # works; follow the same canonical relay relation as public CancelInput.
    _, (resident_id, message_id) = family_facade.relay_holder(holder_id, holder_message_id)
    input_state = repository.input_state(resident_id, message_id)
    status = input_state.get("state")
    if status in TERMINAL_STATUSES:
        return {"already_terminal": True, "input_state": input_state}
    message = repository.message(holder_id, holder_message_id)
    if (not message or message.get("author_id") != original["author_id"]
            or repository.message_business_ref(holder_id, holder_message_id) != mark):
        raise PermissionError("待撤回副本不属于这个门面原请求")
    if status in {"running", "stopping"}:
        if not withdrawing:
            raise ValueError("原成员正在处理这条请求，先停止本轮再改派")
        return resident_execution_domain.cancel_resident_execution_for_target(
            resident_id, original["author_id"], message_id)
    return _cancel_resident_queue_item(resident_id, original["author_id"], message_id)


def _cancel_resident_queue_item(resident_id: str, actor: str, queue_item_id: str) -> dict:
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后操作队列")
    target_item_id = str(queue_item_id or "").strip()
    if not target_item_id:
        raise ValueError("queue_item_id required")
    now = resident_domain_common.now_iso()
    # A waiting info is not in the queue; withdrawing it ends it before any
    # request carries it (decision_15f7df737ed5).
    info_record = resident_record_domain.find_resident(resident_id)
    if info_record and not family_facade.is_facade(info_record) and resident_held_infos.withdraw(
        info_record, target_item_id, actor_id, manager=True,
    ) is not None:
        conversation_resident_id = str(info_record.get("resident_id") or resident_id)
        resident_conversation_stream.get_repository().set_input_state(
            conversation_resident_id, target_item_id, "cancelled",
            error={"code": "info_withdrawn", "message": "info 已撤回，不再随请求送达"}, updated_at=now,
        )
        return resident_input_queue_domain.resident_operation_result(conversation_resident_id, message_id=target_item_id, cancelled=True)
    if info_record and family_facade.is_facade(info_record):
        # A facade has no queue: a request no member has yet waits as a queued input.
        family_facade.withdraw_request(info_record, target_item_id, actor_id, manager=True)
        return resident_input_queue_domain.resident_operation_result(str(info_record.get("resident_id") or resident_id),
                                          message_id=target_item_id, cancelled=True)
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        if not record:
            raise KeyError("resident not found")
        execution = resident_execution_work.read(record)
        held_head = (resident_execution_work.is_execution_held(execution)
                     and resident_input_queue_domain.queue_item_matches(execution, target_item_id))
        if held_head:
            message_id = str(execution["user_message_id"])
        else:
            selected = next((item for item in resident_execution_work.normalized_queue(execution)
                             if resident_input_queue_domain.queue_item_matches(item, target_item_id)), None)
            if selected is None:
                return _withdraw_group_member(record, execution, target_item_id, now)
            message_id = str(selected["user_message_id"])
            resident_input_queue_domain.withdraw_waiting_inputs(record, execution, [message_id], now)
    if held_head:
        return dict(resident_execution_domain.cancel_resident_execution_for_target(
            resident_id, actor_id, message_id, continue_queue=True,
        ))
    return resident_input_queue_domain.resident_operation_result(resident_id, message_id=message_id, cancelled=True)


def _withdraw_group_member(record, job, message_id: str, now: str) -> dict:
    """Under the Resident lock, withdraw one original and preserve its siblings.

    The immutable old group ends as split; remaining originals occupy its
    position in the same order. Queue publication and terminal facts commit
    together, so promotion cannot acquire a partially withdrawn group.
    """
    from . import catalog as resident_catalog

    resident_id = record["resident_id"]
    repository = resident_conversation_stream.get_repository()
    group_id = resident_mailbox.group_of(record, message_id)
    queue = resident_execution_work.normalized_queue(job)
    position = next((index for index, item in enumerate(queue)
                     if item.get("user_message_id") == group_id), -1)
    if not group_id or position < 0:
        raise KeyError("queue item not found")
    if repository.input_state(resident_id, message_id).get("state") in resident_mailbox.TERMINAL_STATES:
        return {"resident_id": resident_id, "message_id": message_id, "already_terminal": True}
    members = resident_mailbox.expand(queue, [group_id])
    if not any(item.get("user_message_id") == message_id for item in members):
        raise ValueError("这条消息已不在当前等待群体中")

    def commit():
        job["queue"] = queue[:position] + members + queue[position + 1:]
        resident_input_queue_domain.withdraw_waiting_inputs(record, job, [message_id], now)
        repository.set_input_state(
            resident_id, group_id, "cancelled", updated_at=now,
            error={"code": resident_mailbox.SPLIT_REASON, "message": "撤回一条原消息，剩余成员按原顺序等待"},
        )

    resident_catalog.get_catalog().state_store.transaction(commit)
    return resident_input_queue_domain.resident_operation_result(
        resident_id, message_id=message_id, cancelled=True, split_group_message_id=group_id,
    )


def _reordered_ids(
    ids: list[str],
    *,
    message_id: str,
    before_message_id: str,
    after_message_id: str,
    order: list[str] | None,
) -> list[str]:
    """The waiting order after one relative move or a complete permutation (decision_15f7df737ed5)."""

    if order is not None:
        wanted = [str(item or "").strip() for item in order]
        if len(set(wanted)) != len(wanted) or sorted(wanted) != sorted(ids):
            raise ValueError("order 必须恰好包含当前全部等待消息 ID，不能重复、遗漏或多出")
        return wanted
    anchor = str(before_message_id or after_message_id or "").strip()
    if bool(before_message_id) == bool(after_message_id):
        raise ValueError("调序需要 before_message_id 与 after_message_id 中的一个")
    if message_id not in ids or anchor not in ids:
        raise ValueError("要移动的消息或参照消息不在等待队列中")
    if anchor == message_id:
        raise ValueError("参照消息不能是要移动的消息本身")
    rest = [item for item in ids if item != message_id]
    position = rest.index(anchor) + (0 if before_message_id else 1)
    return rest[:position] + [message_id] + rest[position:]


def reorder_resident_queue(
    resident_id: str,
    actor: str,
    *,
    message_id: str = "",
    before_message_id: str = "",
    after_message_id: str = "",
    order: list[str] | None = None,
) -> dict[str, Any]:
    """Change only the waiting order; times, authors and contents stay as they were."""


    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后操作队列")
    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    now = resident_domain_common.now_iso()
    with resident_record_domain.state_lock(target.resident_id):
        record = resident_record_domain.find_resident(target.resident_id)
        if not record:
            raise KeyError("resident not found")
        job = resident_execution_work.read(record)
        queue = resident_execution_work.public_waiting_queue(job)
        if not queue:
            raise ValueError("等待队列为空，没有可以调序的消息")
        ids = [str(item.get("user_message_id") or "") for item in queue]
        wanted = _reordered_ids(
            ids,
            message_id=str(message_id or "").strip(),
            before_message_id=str(before_message_id or "").strip(),
            after_message_id=str(after_message_id or "").strip(),
            order=order,
        )
        if wanted != ids:
            by_id = {str(item.get("user_message_id") or ""): item for item in queue}
            resident_execution_work.replace_waiting_queue(job, [by_id[item] for item in wanted], now)
            job["updated_at"] = now
            resident_execution_work.write(record, job)
            record["session_state"] = resident_record_domain.record_backend_session_state(record)
            record["updated_at"] = now
            resident_record_domain.save_resident_record(record)
    return resident_input_queue_domain.resident_operation_result(target.resident_id, reordered=wanted != ids, order=wanted)


def set_mailbox_item_hold(resident_id: str, actor: str, message_id: str, held: bool) -> dict[str, Any]:
    """Hold/resume one unadmitted request without changing its queue position."""
    if type(held) is not bool:
        raise ValueError("held 必须是布尔值")
    organizer = resident_mailbox.organizer_id(actor)
    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    now = resident_domain_common.now_iso()
    with resident_record_domain.state_lock(target.resident_id):
        record = resident_record_domain.find_resident(target.resident_id)
        if not record:
            raise KeyError("resident not found")
        if not resident_access.can_manage(record, organizer):
            raise PermissionError("只有对该 Resident 有整理权限的主体可以暂存或恢复消息")
        if family_facade.is_facade(record):
            raise resident_mailbox.MailboxConflict("Family 门面的路由请求不属于成员等待队列，不能在门面暂存")
        job = resident_execution_work.read(record)
        head = str(job.get("user_message_id") or "") == message_id
        selected = job if head and resident_execution_work.is_execution_held(job) else next(
            (item for item in resident_execution_work.normalized_queue(job)
             if item.get("user_message_id") == message_id), None)
        if (selected is None or selected.get("submitted_at") or selected.get("intake_admitted_at")
                or (selected is not job and selected.get("execution_id"))):
            raise resident_mailbox.MailboxConflict("这条消息已被接单或不在等待队列中，不能暂存或恢复")
        changed = resident_execution_work.is_mailbox_held(selected) != held
        if changed:
            resident_execution_work.set_mailbox_hold(selected, held)
            if selected is not job:
                queue = resident_execution_work.normalized_queue(job)
                for item in queue:
                    if item.get("user_message_id") == message_id:
                        resident_execution_work.set_mailbox_hold(item, held)
                job["queue"] = queue
            job["updated_at"] = now
            resident_execution_work.write(record, job)
            record["updated_at"] = now
            resident_record_domain.save_resident_record(record)
    return resident_input_queue_domain.resident_operation_result(
        target.resident_id, message_id=message_id, held=held, changed=changed,
    )


def inject_resident_queue_input_into_active_turn(
    resident_id: str,
    actor: str,
    queue_item_id: str,
) -> dict[str, Any]:
    target = resident_record_domain.resolve_resident_admission_target(
        resident_id,
        actor,
        require_visible=True,
    )
    result = resident_input_queue_domain.inject_queued_input_into_active_turn(
        target.resident_id,
        actor,
        queue_item_id,
    )
    return {**result, "queue": resident_execution_work.public_queue(
        resident_conversation_stream.get_repository(), target.resident_id,
        resident_execution_work.read(target.record),
    )}


def clear_resident_queued_inputs(resident_id: str, actor: str) -> dict[str, Any]:

    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    resident_id = target.resident_id
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        if not record:
            raise KeyError("resident not found")
        current = resident_execution_work.read(record)
        message_ids = [item["user_message_id"] for item in resident_execution_work.normalized_queue(current)]
        held_head = (str(current.get("user_message_id") or "")
                     if resident_execution_work.is_execution_held(current) else "")
        if message_ids:
            resident_input_queue_domain.withdraw_waiting_inputs(record, current, message_ids, resident_domain_common.now_iso())
    # Already admitted Executions belong to Stop, not ClearMailbox. A held head
    # has not been admitted; cancellation revalidates its input identity.
    errors = []
    if held_head:
        try:
            resident_execution_domain.cancel_resident_execution_for_target(resident_id, canonical_actor_id(actor), held_head, continue_queue=False)
            message_ids.append(held_head)
        except (KeyError, ValueError, PermissionError, RuntimeError) as error:
            errors.append({"message_id": held_head, "error": str(error)})
    return resident_input_queue_domain.resident_operation_result(
        resident_id, cleared_count=len(message_ids), cleared_message_ids=message_ids,
        skipped_message_ids=[], errors=errors,
    )


def cancel_resident_queued_input(
    resident_id: str,
    actor: str,
    queue_item_id: str,
) -> dict[str, Any]:
    target = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor,
        require_visible=True,
    )
    result = _cancel_resident_queue_item(
        target.resident_id,
        actor,
        queue_item_id,
    )
    return dict(result)


def merge_resident_queue_items(resident_id: str, actor: str, message_ids: Iterable[object]) -> dict[str, Any]:
    """Replace the selected waiting items with one Mailbox group message at the earliest one's position."""

    organizer = resident_mailbox.organizer_id(actor)
    ids = resident_mailbox.ordered_ids(message_ids)
    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    group_id = message_identity()
    now = resident_domain_common.now_iso()
    with resident_record_domain.state_lock(target.resident_id):
        record = resident_record_domain.find_resident(target.resident_id)
        if not record:
            raise KeyError("resident not found")
        if not resident_access.can_manage(record, organizer):
            raise PermissionError("只有对该 Resident 有整理权限的主体可以合并消息")
        job = resident_execution_work.read(record)
        queue = resident_execution_work.public_waiting_queue(job) if resident_execution_work.is_active(job) else []
        members = resident_mailbox.expand(queue, ids)
        resident_mailbox.check_compatible(target.resident_id, members)
        messages = {
            str(item.get("user_message_id") or ""): dict(item.get("input_message") or {}) for item in members
        }
        group = resident_mailbox.group_message(group_id, members, organizer, now)
        item = resident_mailbox.group_item(group, members, resident_mailbox.assembled_prompt(members, messages), organizer=organizer)
        selected = set(ids)
        position = min(index for index, entry in enumerate(queue) if str(entry.get("user_message_id") or "") in selected)
        superseded = [
            str(entry.get("user_message_id") or "") for entry in queue
            if str(entry.get("user_message_id") or "") in selected and resident_mailbox.is_group_item(entry)
        ]
        remaining = [entry for entry in queue if str(entry.get("user_message_id") or "") not in selected]
        remaining.insert(position, item)
        resident_execution_work.replace_waiting_queue(job, remaining, now)
        job["updated_at"] = now
        from ..state_store import get_lineage_data_store
        with invariant_locks.resident_conversation_lock(target.resident_id), get_lineage_data_store().database.transaction():
            resident_lifecycle_domain.accept_resident_user_message(target.resident_id, group)
            resident_execution_work.write(record, job)
            record["session_state"] = resident_record_domain.record_backend_session_state(record)
            record["updated_at"] = now
            resident_record_domain.save_resident_record(record)
            repository = resident_conversation_stream.get_repository()
            for old_group in superseded:
                repository.set_input_state(target.resident_id, old_group, "cancelled",
                                           error={"code": resident_mailbox.SPLIT_REASON, "message": f"已并入 {group_id}"})
    member_ids = [str(entry.get("user_message_id") or "") for entry in members]
    return resident_input_queue_domain.resident_operation_result(
        target.resident_id, group_message_id=group_id, member_message_ids=member_ids, message_id=group_id,
    )


def split_resident_queue_item(resident_id: str, actor: str, group_id: str) -> dict[str, Any]:
    """Put a waiting Mailbox group's members back at its position, in order; the group ends as cancelled."""

    organizer = resident_mailbox.organizer_id(actor)
    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    group_id = str(group_id or "").strip()
    now = resident_domain_common.now_iso()
    with resident_record_domain.state_lock(target.resident_id):
        record = resident_record_domain.find_resident(target.resident_id)
        if not record:
            raise KeyError("resident not found")
        if not resident_access.can_manage(record, organizer):
            raise PermissionError("只有对该 Resident 有整理权限的主体可以拆分群体消息")
        job = resident_execution_work.read(record)
        queue = resident_execution_work.public_waiting_queue(job) if resident_execution_work.is_active(job) else []
        position = next((index for index, entry in enumerate(queue)
                         if str(entry.get("user_message_id") or "") == group_id), -1)
        if position < 0:
            raise resident_mailbox.MailboxConflict("这条群体消息已开始执行或不在等待队列中，不能拆分")
        item = queue[position]
        if not resident_mailbox.is_group_item(item):
            raise resident_mailbox.MailboxConflict("这条消息不是群体消息")
        members = resident_mailbox.expand(queue, [group_id])
        resident_execution_work.replace_waiting_queue(job, queue[:position] + members + queue[position + 1:], now)
        job["updated_at"] = now
        resident_execution_work.write(record, job)
        record["session_state"] = resident_record_domain.record_backend_session_state(record)
        record["updated_at"] = now
        resident_record_domain.save_resident_record(record)
    resident_conversation_stream.get_repository().set_input_state(
        target.resident_id, group_id, "cancelled", error={"code": resident_mailbox.SPLIT_REASON, "message": "Mailbox 拆分"},
    )
    member_ids = [str(entry.get("user_message_id") or "") for entry in members]
    return resident_input_queue_domain.resident_operation_result(
        target.resident_id, group_message_id=group_id, member_message_ids=member_ids, message_id=group_id,
    )
