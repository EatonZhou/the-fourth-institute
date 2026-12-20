"""Requeue stopped rounds from their checkpoints, and the Mailbox recovery view.

Checkpoints are kept by ``resident_input_checkpoints``.
Stopped rounds and accepted requests without an execution location can requeue.
Mailbox views read Execution outcomes and admitted message references from Agent.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


from . import conversation_stream as resident_conversation_stream, input_checkpoints as resident_input_checkpoints, held_infos as resident_held_infos, execution_work as resident_execution_work, lineage as resident_lineage, mailbox as resident_mailbox, state as resident_state
from .mailbox import MailboxConflict
from ..family import relay_ledger
from ..state_store import get_lineage_data_store
from . import conversation_records as resident_conversation_records

REQUEUEABLE_STATES = frozenset({"cancelled", "failed"})
PREVIEW_CHARS = 200


class DisplacedInput(MailboxConflict):
    """The Family has handed this request to another member."""


@dataclass(frozen=True)
class _MissingImages:
    directory: Path
    media: list

    def stage(self, message_id):
        from .media_domain import stage_resident_input_images

        sources = []
        for part in self.media:
            source = part.get("original_source")
            if source and not Path(part["source"]).is_file():
                if not Path(source).is_file():
                    raise MailboxConflict("这一轮的图片附件已经清理，不能放回队列；请重新发送这条消息")
                part = {**part, "source": source}
            sources.append(part)
        staged = stage_resident_input_images(sources, self.directory, message_id)
        return [{**new, "original_source": old.get("original_source") or new.get("original_source")}
                for old, new in zip(self.media, staged, strict=True)]


def _mailbox_input(entry: Mapping[str, Any]) -> dict[str, Any]:
    from ..state_store import STORED_INPUT_MESSAGE
    item = copy.deepcopy(entry.get("item") or {})
    if item.pop(STORED_INPUT_MESSAGE, False):
        item["input_message"] = copy.deepcopy(entry["message"])
    return resident_input_checkpoints.queue_item(item)


def _accepted_checkpoint(record: Mapping[str, Any], message_id: str) -> dict[str, Any]:
    """Recover preparation only from this Resident's accepted Mailbox rows.

    Receipts and instruction references prove acceptance, not message content.
    In particular, a group's assembled prompt cannot recreate missing members.
    """
    resident_id = resident_lineage.resident_id(record)
    stored = get_lineage_data_store().mailbox_entry(resident_id, message_id)
    if not stored or stored["place"] != "pending" or stored["group_id"]:
        raise MailboxConflict(f"没有可恢复的原始接收记录：{message_id}")
    item = _mailbox_input(stored)
    message = item.get("input_message") or {}
    ids = [str(m.get("message_id") or "") for p in message.get("content_parts") or []
           if p.get("type") == "mailbox" for m in p.get("members") or []]
    if ids:
        entries = {entry["message_id"]: entry for entry in get_lineage_data_store().mailbox_entries(
            [resident_id], message_ids=ids,
        )}
        missing = [mid for mid in ids if mid not in entries or not entries[mid].get("item")]
        if missing:
            raise MailboxConflict("缺少确切原消息或接收封装，不能恢复：" + "、".join(missing))
        if any(entries[mid]["place"] != "pending" or entries[mid]["group_id"] != message_id for mid in ids):
            raise MailboxConflict("群体成员已有其他位置或归属，不能恢复")
        item["mailbox_members"] = [_mailbox_input(entries[mid]) for mid in ids]
    return {"message_id": message_id, "kind": "group" if ids else "request", "item": item, "infos": []}


def _validate_recovery_item(record: Mapping[str, Any], item: Mapping[str, Any], job: Mapping[str, Any], *, repository=None) -> None:
    """Validate every exact local envelope before changing any message or queue."""
    from . import input_scope as resident_input_scope
    repository = repository or resident_conversation_stream.get_repository()
    resident_id = resident_lineage.resident_id(record)
    root_id = str(item.get("user_message_id") or "")
    seen: set[str] = set()
    messages = {}
    for value in resident_execution_work.input_items(item):
        message_id = str(value.get("user_message_id") or "")
        message = value.get("input_message") or {}
        if (not message_id or message_id in seen or message.get("message_id") != message_id
                or message.get("role") != "user" or not message.get("author_id")
                or not message.get("created_at") or not isinstance(message.get("content_parts"), list)
                or not value.get("actor")):
            raise MailboxConflict(f"缺少确切原消息或接收封装，不能恢复：{message_id or root_id}")
        seen.add(message_id)
        messages[resident_id, message_id] = message
        if (value.get("operation") or resident_execution_work.is_compact(value)
                or value.get("activation_policy") == "attach_to_next"
                or resident_input_scope.get(resident_id, message_id)):
            raise MailboxConflict(f"该输入不是可恢复的普通请求：{message_id}")
        if message_id != root_id:
            previous = repository.input_state(resident_id, message_id)
            location = resident_execution_work.input_location(resident_id, message_id, job)
            group = resident_mailbox.group_of(record, message_id)
            error_group = (previous.get("error") or {}).get("grouped_into_message_id")
            if not error_group:
                # Execution receipts can finish a member without the Mailbox
                # error marker. Their recorded primary input is the same
                # authoritative group relationship, not prompt-derived data.
                error_group = (previous.get("work") or {}).get("primary_message_id")
            if location is not None or (group and group != root_id and error_group != root_id):
                raise MailboxConflict(f"成员已有执行位置或属于其他群体：{message_id}")
            if previous["state"] != "queued" and not (
                previous["state"] in REQUEUEABLE_STATES and error_group == root_id
            ):
                raise MailboxConflict(f"成员不能随此群体恢复：{message_id}")
        try:
            repository.validate_message_identity(resident_id, message)
        except KeyError:
            stored = repository.agent_data.group_source_message(resident_id, message_id)
            if stored is not None:
                public = resident_conversation_records.message_from_storage(stored)
                fields = resident_conversation_records.immutable_message_fields
                if fields(public) != fields(message):
                    raise MailboxConflict(f"原消息前像冲突：{message_id}")
        expected = [str(m.get("message_id") or "") for p in message["content_parts"]
                    if p.get("type") == "mailbox" for m in p.get("members") or []]
        actual = [str(m.get("user_message_id") or "") for m in value.get("mailbox_members") or []]
        if expected != actual or (expected and message.get("author_id") != "mailbox"):
            raise MailboxConflict(f"群体原成员或顺序不一致：{message_id}")

    if relay_ledger.displaced_inputs(messages, for_update=True):
        raise DisplacedInput("原请求正在改派、已改派或已撤回，不能恢复旧副本")


def _failed_predecessor(repository, resident_id, message_id, execution_id):
    if not execution_id:
        return ''
    original = repository.agent_data.execution(execution_id) or {}
    if (original.get('agent_id') == resident_id and original.get('status') in REQUEUEABLE_STATES
            and any(value.get('message_id') == message_id and value.get('role') == 'primary'
                    for value in original.get('inputs') or [])):
        return execution_id
    return ''


def _validate_recovery_infos(
    record: Mapping[str, Any], entry: Mapping[str, Any], job: Mapping[str, Any], *, repository=None,
) -> list[dict[str, Any]]:
    """Validate all carried infos before reopening anything, under the retry locks/transaction."""
    from management_common.database.time import instant

    infos = entry.get("infos") or []
    if not isinstance(infos, list) or any(not isinstance(info, dict) for info in infos):
        raise MailboxConflict("恢复检查点的 info 引用不完整")
    resident_id = resident_lineage.resident_id(record)
    root_id = str(entry.get("message_id") or "")
    execution_id = str(entry.get("execution_id") or "")
    repository = repository or resident_conversation_stream.get_repository()
    if not execution_id:
        # Accepted inputs may not have reached reservation. An existing round
        # cannot use a lost checkpoint reference to bypass its info-set check.
        if not infos:
            previous = repository.agent_data.latest_input_execution(resident_id, root_id)
            if previous is None:
                return []
            # A previously approved retry may have lost only its preparation
            # position in the older headless-queue path. Its exact local
            # accepted envelope carries the immutable failed predecessor.
            # Infos were already restored by that earlier requeue and now
            # follow their own held/delivered lifecycle; do not replay them.
            predecessor = str((entry.get('item') or {}).get('retry_of_execution_id') or '')
            if (predecessor and previous.get('execution_id') == predecessor
                    and previous.get('status') in REQUEUEABLE_STATES
                    and repository.input_status(resident_id, root_id)['state'] == 'queued'):
                if _failed_predecessor(repository, resident_id, root_id, predecessor):
                    return []
        raise MailboxConflict("恢复检查点缺少原 Execution 附带身份")
    execution = repository.agent_data.execution(execution_id) or {}
    inputs = {value["message_id"]: value for value in execution.get("inputs") or []}
    ids = [str(info.get("message_id") or "") for info in infos]
    if (execution.get("agent_id") != resident_id or inputs.get(root_id, {}).get("role") != "primary"
            or not all(ids) or len(set(ids)) != len(ids)
            or set(ids) != {mid for mid, value in inputs.items() if value["role"] == "info"}):
        raise MailboxConflict("恢复检查点的 info 与原 Resident/Execution 附带身份不一致")
    store = get_lineage_data_store()
    states = repository.input_statuses_by_id([(resident_id, mid) for mid in ids])
    receipts = store.terminal_input_receipts([(resident_id, mid) for mid in ids])
    fields = resident_conversation_records.immutable_message_fields
    for info, message_id in zip(infos, ids):
        message = repository.message(resident_id, message_id)
        state = states.get((resident_id, message_id))
        if (message is None or state is None or message.get("role") != "user"
                or not message.get("created_at") or not isinstance(message.get("content_parts"), list)
                or not info.get("author_id") or message.get("author_id") != info["author_id"]):
            raise MailboxConflict(f"缺少同 Resident 的 info 原件、接收记录或身份冲突：{message_id}")
        try:
            held_at = instant(info.get("held_at") or entry.get("started_at"))
        except (TypeError, ValueError):
            held_at = None
        if held_at is None or held_at != instant(inputs[message_id]["accepted_at"]):
            raise MailboxConflict(f"info 的原附带时间冲突：{message_id}")
        owned = job if resident_execution_work.is_active(job) else {
            "queue": resident_execution_work.normalized_queue(job),
        }
        located = any(value.get("user_message_id") == message_id
                      for value in resident_execution_work.input_items(owned))
        original = repository.agent_data.latest_input_execution(resident_id, message_id) or {}
        waiting = store.mailbox_entry(resident_id, message_id)
        if (located or original.get("execution_id") != execution_id
                or (waiting and (waiting["place"] != "info" or waiting["group_id"]))):
            raise MailboxConflict(f"info 已有其他执行位置或归属：{message_id}")
        if waiting:
            public = resident_conversation_records.message_from_storage(waiting["message"])
            if fields(public) != fields(message) or waiting["author_id"] != message["author_id"]:
                raise MailboxConflict(f"info 原消息前像冲突：{message_id}")
        # Consumption completes the info independently of its carrier's outcome.
        # A projected terminal receipt of this exact round is also retryable;
        # an explicit terminal state (notably info_withdrawn) is not that receipt.
        receipt = receipts.get((resident_id, message_id), {})
        retryable = state["state"] == "queued" or (
            state["state"] == "completed" and message.get("released_with") == root_id
        ) or (state["state"] in REQUEUEABLE_STATES and receipt.get("execution_id") == execution_id)
        if not retryable or (state.get("error") or {}).get("code") == "info_withdrawn":
            raise MailboxConflict(f"info 已独立结束或撤回，不能随这一轮恢复：{message_id}")
    return copy.deepcopy(infos)


def requeue(
    resident_id: str, actor: str, message_id: str, *,
    portal_reason: str = "", automatic: bool = False,
) -> dict[str, Any]:
    """Restore a round; only background recovery spends the automatic retry budget.

    The caller's identity does not classify the operation. ``portal_reason``
    authorizes a Portal-internal callback; ``automatic`` identifies background
    recovery independently of that authorization.
    """

    from . import input_queue_domain, record_domain

    organizer = resident_mailbox.organizer_id(actor)
    target = record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=not bool(portal_reason))
    message_id = str(message_id or "").strip()
    if not message_id:
        raise ValueError("message_id required")
    def restore(prepared=None):
        return _restore_round(target.resident_id, organizer, message_id, portal_reason, automatic, prepared)

    ids = restore()
    if isinstance(ids, _MissingImages):
        # A retained checkpoint normally still owns its staged files. Only
        # recovery of an older copy needs a second, fully validated attempt.
        ids = restore((ids, ids.stage(message_id)))
    return input_queue_domain.resident_operation_result(target.resident_id, message_id=message_id, message_ids=ids)


def _restore_round(resident_id, organizer, message_id, portal_reason, automatic, prepared):
    from ..family import facade as family_facade
    from .. import invariant_locks
    from . import access as resident_access, domain_common as resident_domain_common, record_domain as resident_record_domain
    from . import backend as resident_backend

    from management_portal.execution.transaction_facts import InputFacts
    store = get_lineage_data_store()
    with (resident_record_domain.state_lock(resident_id),
          invariant_locks.resident_conversation_lock(resident_id),
          store.database.transaction() as connection):
        repository = resident_conversation_stream.ResidentConversationRepository(store, InputFacts(connection))
        now = resident_domain_common.now_iso()
        record = resident_record_domain.find_resident(resident_id)
        if not record:
            raise KeyError("resident not found")
        if not portal_reason and not resident_access.can_manage(record, organizer):
            raise PermissionError("只有对该 Resident 有整理权限的主体可以把消息放回队列")
        if family_facade.is_facade(record):
            raise MailboxConflict("Family 门面不执行，没有可以放回的一轮")
        try:
            previous = repository.input_status(resident_id, message_id)
        except KeyError as exc:
            raise MailboxConflict("这一轮的输入记录已不在，不能放回队列") from exc
        job = resident_execution_work.read(record)
        active = resident_execution_work.is_active(job)
        if resident_execution_work.input_location(resident_id, message_id, job) is not None:
            if (active and job.get("user_message_id") == message_id) or any(
                item.get("user_message_id") == message_id for item in resident_execution_work.normalized_queue(job)
            ):
                if not active and record.get("intake_open") is not False:
                    resident_execution_work.write(record, job)
                return [message_id]
            raise MailboxConflict("这条消息已在等待或正在处理")
        entry = next((item for item in resident_input_checkpoints.checkpoints(record) if item.get("message_id") == message_id), None)
        if entry is None:
            group_id = resident_mailbox.group_of(record, message_id)
            if group_id:
                raise MailboxConflict(f"这条消息属于群体消息 {group_id}，请放回整个群体")
            if previous["state"] != "queued" or automatic:
                raise MailboxConflict("这一轮没有可恢复的检查点或未完成接收记录")
            entry = _accepted_checkpoint(record, message_id)
        status = str(previous.get("state") or "")
        if status not in REQUEUEABLE_STATES and status != "queued":
            raise MailboxConflict({
                "completed": "这一轮已经完成，不能放回队列；需要重做时请重新发送",
                "running": "这一轮正在进行，不能放回队列",
            }.get(status, f"这一轮的状态是 {status}，不能放回队列"))
        if automatic:
            from .work_recovery import MAX_RECOVERY_ATTEMPTS, recovery_entry, set_recovery_entry
            # A scheduled recovery can arrive after a stop or a policy change.
            recovery = recovery_entry(record, message_id)
            if status != "failed" or recovery.get("disabled"):
                raise MailboxConflict("仅允许自动恢复仍然失败且未禁用恢复的输入")
            attempts = int(recovery.get("attempts") or 0)
            if attempts >= MAX_RECOVERY_ATTEMPTS:
                raise MailboxConflict("同一输入已自动恢复两次；如需继续，请显式恢复原消息")
        if not isinstance(entry.get("item"), dict):
            raise MailboxConflict("这一轮没有保留可放回的原始记录")
        item = resident_input_checkpoints.queue_item(entry["item"])
        if str(item.get("user_message_id") or "") != message_id:
            raise MailboxConflict("恢复检查点的输入身份不一致")
        _validate_recovery_item(record, item, job, repository=repository)
        infos = _validate_recovery_infos(record, entry, job, repository=repository)
        # Only this recovery owner may mark a fresh reservation as an explicit
        # retry. Pre-reservation accepted orphans have no terminal predecessor.
        predecessor = item.pop("retry_of_execution_id", "")
        predecessor = str(entry.get("execution_id") or predecessor or "")
        verified = _failed_predecessor(repository, resident_id, message_id, predecessor)
        if predecessor and not verified:
            raise MailboxConflict("原执行尚未失败或取消，不能放回队列")
        # A displaced queued receipt needs additional evidence that no
        # newer round owns it. For a terminal retry the exact checkpoint
        # is authoritative: creation timestamps can tie or arrive out of
        # order across repeated failed preparations.
        if status == "queued" and entry.get("execution_id"):
            latest = repository.agent_data.latest_input_execution(resident_id, message_id) or {}
            if latest.get("execution_id") != verified:
                raise MailboxConflict("这条消息已有其他执行，不能恢复旧轮次")
        if verified:
            item['retry_of_execution_id'] = verified
        item["enqueued_at"] = now
        media = [dict(part) for part in item.get("input_media") or [] if isinstance(part, Mapping)]
        if prepared:
            source, staged = prepared
            if media != source.media or resident_record_domain.sessions_path(record) != source.directory:
                raise MailboxConflict("恢复检查点的图片附件已变化")
            media = staged
        elif any(part.get("original_source") and not Path(part.get("source") or "").is_file() for part in media):
            return _MissingImages(resident_record_domain.sessions_path(record), media)
        item["input_media"] = media
        if resident_backend.record_session_id(record):
            # The Resident has a session now; the round no longer creates one.
            item.pop("bootstrap_session", None)
        members = [str(value["user_message_id"]) for value in item.get("mailbox_members") or []]
        for value in resident_execution_work.input_items(item):
            repository.accept_user_message(resident_id, value["input_message"])
        # Restore all receipts in the same transaction. No caller consumes
        # an intermediate projection before the queue has been rebuilt.
        for reopened in [message_id, *members, *(info["message_id"] for info in infos)]:
            repository.inputs.reopen_input_status(resident_id, reopened)
        resident_held_infos.restore(record, infos, repository=repository)
        # Delete only the previous round's checkpoint. Reserving a new round
        # below captures its own original preparation in the same transaction.
        resident_input_checkpoints.forget(record, message_id)
        waiting = [item, *resident_execution_work.normalized_queue(job)]
        if active:
            job.update(queue=waiting, updated_at=now)
        else:
            job[resident_state.INTAKE_FIELD] = resident_record_domain.resident_intake_state(record)
            resident_execution_work.advance_waiting(job, waiting, now)
        resident_execution_work.write(record, job)
        if not active:
            record["session_state"] = resident_record_domain.record_backend_session_state(record)
            record["last_error"] = ""
        if automatic:
            set_recovery_entry(record, message_id, attempts=attempts + 1, recovered_by=organizer,
                               recovered_at=now, disabled=False)
        record["updated_at"] = now
        resident_record_domain.save_resident_record(record)
    return [message_id, *(info["message_id"] for info in infos)]


def _preview(message: Mapping[str, Any], fallback: str = "") -> str:
    text = " ".join(
        str(part.get("text") or "")
        for part in message.get("content_parts") or []
        if isinstance(part, Mapping) and part.get("type") == "text" and part.get("text")
    )
    return " ".join((text or str(fallback or "")).split())[:PREVIEW_CHARS]


def _summary(message: Mapping[str, Any], message_id: str, *, fallback_author: str = "", fallback_time: str = "",
             preview: str = "") -> dict[str, Any]:
    summary = {
        "message_id": message_id,
        "author_id": str(message.get("author_id") or fallback_author or ""),
        "created_at": str(message.get("created_at") or fallback_time or ""),
        "preview": _preview(message, preview),
    }
    attachments = sum(
        1 for part in message.get("content_parts") or []
        if isinstance(part, Mapping) and part.get("type") in {"image", "file"}
    )
    if attachments:
        summary["attachments"] = attachments
    if isinstance(message.get("origin"), Mapping):
        summary["origin"] = copy.deepcopy(dict(message["origin"]))
    return summary


def view(resident_id: str, actor: str) -> dict[str, Any]:
    """What the Mailbox tab shows: waiting items and infos, the round in progress, and the recent checkpoints."""

    from ..family import facade as family_facade
    from . import access as resident_access, record_domain as resident_record_domain

    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    record = target.record
    resident_id = target.resident_id
    try:
        in_lineage = bool(resident_lineage.lineage_id(record))
    except (KeyError, ValueError):
        in_lineage = False
    repository = resident_conversation_stream.get_repository()

    # One revision owns both the head and its queue. A second read across
    # promotion can show a message twice (or omit it). The active ID only
    # needs Society progress, not a scheduler snapshot or the running prompt.
    job = repository.state_store.executions.queue_publication(resident_id)["state"]
    state = resident_execution_work.conversation_state(
        job, intake_state=resident_record_domain.resident_intake_state(record),
    )
    visible_queue = resident_execution_work.public_waiting_items(repository, resident_id, job)
    groups = {
        str(item.get("user_message_id") or ""): list(item.get("mailbox_members") or [])
        for item in job.get("queue") or [] if item.get("mailbox_members")
    }
    pending: list[dict[str, Any]] = []
    from . import initialization as resident_initialization
    if resident_initialization.blocked(record):
        seen = {str(i.get('message_id') or '') for i in visible_queue}
        for waiting in resident_initialization.waiting_inputs(record, job):
            mid = str(waiting.get('user_message_id') or '')
            if mid and mid not in seen:
                visible_queue.append({'message_id': mid, 'author_id': waiting.get('actor', ''),
                                      'enqueued_at': waiting.get('enqueued_at', '')})
                seen.add(mid)
    held_infos = resident_held_infos.peek(record) if in_lineage and not family_facade.is_facade(record) else []
    missing_groups = [
        (resident_id, str(item["message_id"])) for item in visible_queue
        if item.get("author_id") == "mailbox" and item.get("message_id") and item["message_id"] not in groups
    ]
    member_ids = resident_mailbox.members_of_many(missing_groups) if missing_groups else {}
    pending_ids = [item.get("message_id") for item in visible_queue]
    pending_ids.extend(info.get("message_id") for info in held_infos)
    for members in member_ids.values():
        pending_ids.extend(members)
    # Use one current receipt query, without the replies and execution work
    # that input_state would load for every historical round.
    active_id = str(state.get("active_message_id") or "")
    # Requeue preserves the message ID. Only the newest round owns its
    # current receipt. An older round's infos must not follow the retry.
    recorded = resident_input_checkpoints.recent_executions(resident_id)
    latest = {}
    active_entry = {}
    for entry in reversed(recorded):
        mid = str(entry.get("message_id") or "")
        if mid == active_id:
            if active_id and entry.get("execution_id") == job.get("execution_id"):
                active_entry = entry
        elif mid:
            latest.setdefault(mid, entry)
    statuses = repository.input_statuses_by_id([(resident_id, mid) for mid in latest], fresh=True)
    recent_entries = []
    rounds = [(active_id, active_entry)] if active_id else []
    for mid, entry in latest.items():
        receipt = statuses.get((resident_id, mid))
        if receipt and receipt.get("state") in resident_input_checkpoints.FINISHED_STATES:
            recent_entries.append((mid, entry, receipt))
            rounds.append((mid, entry))

    wanted = [(resident_id, str(mid)) for mid in pending_ids if mid]
    for mid, entry in rounds:
        wanted.append((resident_id, mid))
        wanted.extend((resident_id, str(info["message_id"])) for info in entry.get("infos") or []
                      if isinstance(info, Mapping) and info.get("message_id"))
    stored_messages = repository.messages.stored_messages_many(wanted) if wanted else {}
    round_groups = [
        (resident_id, mid) for mid, entry in rounds
        if entry.get("kind") == "group" or (not entry.get("kind")
            and stored_messages.get((resident_id, mid), {}).get("author_id") == "mailbox")
    ]
    round_members = resident_mailbox.members_of_many(round_groups) if round_groups else {}
    missing = {(resident_id, mid) for ids in round_members.values() for mid in ids} - stored_messages.keys()
    if missing:
        stored_messages.update(repository.messages.stored_messages_many(list(missing)))

    pending_messages = {
        str(mid): resident_conversation_records.message_from_storage(stored)
        for mid in pending_ids if mid and (stored := stored_messages.get((resident_id, str(mid)))) is not None
    }

    def message(message_id: str) -> dict[str, Any]:
        stored = stored_messages.get((resident_id, message_id))
        try:
            return resident_conversation_records.message_from_storage(stored) if stored is not None else {}
        except (KeyError, ValueError):
            return {}

    for item in visible_queue:
        item_id = str(item.get("message_id") or "")
        stored = pending_messages.get(item_id, {})
        entry = {
            "kind": "group" if str(item.get("author_id") or "") == "mailbox" else "request",
            **_summary(stored, item_id, fallback_author=str(item.get("author_id") or ""),
                       fallback_time=str(item.get("enqueued_at") or ""), preview=str(item.get("content_preview") or "")),
            "enqueued_at": str(item.get("enqueued_at") or ""),
        }
        if entry["kind"] == "group":
            entry["preview"] = " ".join(str(item.get("content_preview") or "").split())[:PREVIEW_CHARS]
            entry["members"] = [
                _summary(dict(member.get("input_message") or {}), str(member.get("user_message_id") or ""),
                         fallback_author=str(member.get("actor") or ""), preview=str(member.get("message") or ""))
                for member in groups.get(item_id) or [] if isinstance(member, Mapping)
            ] or [
                _summary(pending_messages.get(mid, {}), mid) for mid in member_ids.get((resident_id, item_id), [])
            ]
        pending.append(entry)
    for held in held_infos:
        info_id = str(held.get("message_id") or "")
        pending.append({
            "kind": "info",
            **_summary(pending_messages.get(info_id, {}), info_id, fallback_author=str(held.get("author_id") or ""),
                       fallback_time=str(held.get("held_at") or "")),
            "held_at": str(held.get("held_at") or ""),
        })

    needs_checkpoint = any(receipt["state"] in REQUEUEABLE_STATES and not isinstance(entry.get("item"), dict)
                           for _, entry, receipt in recent_entries)
    requeueable = {
        (str(item.get("message_id") or ""), str(item.get("execution_id") or "")): item.get("item")
        for item in resident_input_checkpoints.checkpoints(record)
    } if needs_checkpoint else {}

    candidates = {
        (resident_id, candidate): stored_messages.get((resident_id, candidate), {})
        for mid, _, receipt in recent_entries if receipt["state"] in REQUEUEABLE_STATES
        for candidate in [mid, *round_members.get((resident_id, mid), [])]
    }
    displaced = relay_ledger.displaced_inputs(candidates)

    def round_infos(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [
            _summary(message(str(info.get("message_id") or "")), str(info.get("message_id") or ""),
                     fallback_author=str(info.get("author_id") or ""), fallback_time=str(info.get("held_at") or ""))
            for info in entry.get("infos") or [] if isinstance(info, Mapping) and info.get("message_id")
        ]

    def round_view(message_id: str, entry: Mapping[str, Any]) -> dict[str, Any]:
        stored = message(message_id)
        kind = str(entry.get("kind") or ("group" if stored.get("author_id") == "mailbox" else "request"))
        result = {"kind": kind, **_summary(stored, message_id), "infos": round_infos(entry)}
        if kind == "group":
            members = round_members.get((resident_id, message_id), [])
            result["preview"] = f"Mailbox · {len(members)} 条消息"
            result["members"] = [_summary(message(member_id), member_id) for member_id in members]
        return result

    active = None
    if active_id:
        active = {**round_view(active_id, active_entry), "started_at": str(active_entry.get("started_at") or "")}
    recent: list[dict[str, Any]] = []
    for round_id, entry, input_state in recent_entries:
        status = str(input_state.get("state") or "")
        checkpoint = requeueable.get((round_id, str(entry.get("execution_id") or "")))
        view_entry = {
            **round_view(round_id, entry),
            "state": status,
            "finished_at": str(input_state.get("updated_at") or ""),
            "started_at": str(entry.get("started_at") or ""),
            "can_requeue": status in REQUEUEABLE_STATES and not any(
                (resident_id, mid) in displaced for mid in [round_id, *round_members.get((resident_id, round_id), [])]
            ) and (
                isinstance(checkpoint, dict) or isinstance(entry.get("item"), dict)
            ),
        }
        error = input_state.get("error") if isinstance(input_state.get("error"), Mapping) else {}
        if error.get("message") or error.get("code"):
            view_entry["error"] = str(error.get("message") or error.get("code") or "")[:PREVIEW_CHARS]
        recent.append(view_entry)
    return {
        "resident_id": target.resident_id,
        "pending": pending,
        "active": active,
        "recent": recent,
        "can_organize": bool(resident_access.can_manage(record, actor)),
    }
