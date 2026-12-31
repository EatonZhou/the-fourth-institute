"""Resident domain responsibilities: input queue.

Queued input state: messages, execution acknowledgement, the queue after a
failed execution, queued input joined into the running turn, and the
settings the running turn takes."""
from __future__ import annotations
from typing import Any, Mapping
import copy
import hashlib
import secrets
import sys
import time
from management_common.backoff import delay_at
from management_common.terminal_status import TERMINAL_STATUSES
from management_common.actor_identity import canonical_actor_id
from .. import invariant_locks; from . import conversation_stream as resident_conversation_stream, domain_common as resident_domain_common, execution_provider as resident_execution_provider, execution_work as resident_execution_work, lifecycle_domain as resident_lifecycle_domain, message_contract as resident_message_contract, prompt_domain as resident_prompt_domain, record_domain as resident_record_domain, state as resident_state
from ..domain_ports import execution_port
from .access import ensure_resident_visible_to_actor, resident_deliverable_to_actor as _resident_deliverable_to_actor


def acknowledge_execution(job: dict[str, Any]) -> bool:
    execution_id = resident_execution_work.submitted_execution_id(job)
    if not execution_id:
        return True
    actor = canonical_actor_id(job.get("actor") or "")
    if not actor:
        return False
    service = execution_port.service()
    for attempt in range(5):
        try:
            try:
                service.acknowledge(execution_id, actor=actor)
            except KeyError:
                pass  # An already-pruned execution has no remaining acknowledgement work.
            job["execution_acknowledged"] = True
            resident_execution_work.acknowledge_execution(job)
            return True
        except Exception as exc:
            if execution_port.is_unavailable(exc):
                if attempt >= 4:
                    print(
                        "Resident Execution acknowledgement deferred: "
                        f"{execution_id}: {exc}",
                        file=sys.stderr,
                    )
                    return False
                time.sleep(delay_at(0.1, 0.8, attempt))
                continue
            print(
                "Resident Execution acknowledgement failed: "
                f"{execution_id}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return False
    return False


def queue_item_matches(item: dict[str, Any], queue_item_id: str) -> bool:
    target = str(queue_item_id or "").strip()
    if not target:
        return False
    return target == str(item.get("user_message_id") or "")


def promote_queue_after_failed_execution(
    job: dict[str, Any],
    resident_id: str,
    now: str,
    error_message: str,
    runtime_error: dict[str, Any],
) -> bool:
    queue = resident_execution_work.normalized_queue(job)
    if not queue:
        return False
    failed_execution_id = str(job.get("execution_id") or "")
    if not str(job.get("failure_message_persisted_at") or ""):
        raise RuntimeError("Failed job queue promotion requires a persisted failure message")
    failed_message_id = str(job.get("user_message_id") or "").strip()
    if failed_message_id:
        # Its failure notice answers it in the trace.
        resident_conversation_stream.get_repository().set_input_state(
            resident_id,
            failed_message_id,
            "failed",
            accepted_members=job.get("mailbox_members"),
            error=runtime_error,
            updated_at=now,
        )
    resident_execution_work.advance_waiting(job, queue, now)
    job["previous_execution_failure"] = {
        "execution_id": failed_execution_id,
        "error": error_message[:1000],
        "runtime_error": runtime_error,
        "failed_at": now,
    }
    return True


def build_message(
    role: str,
    content: str,
    author: str = "",
    *,
    message_id: str = "",
    created_at: str = "",
    reply_to_message_id: str = "",
    content_parts: list[dict[str, Any]] | None = None,
    usage: Mapping[str, Any] | None = None,
    execution_id: str = "",
) -> dict[str, Any]:
    if role not in {"user", "agent", "system"}:
        raise ValueError("Resident Message role must be user, agent, or system")
    identity = resident_message_contract.message_identity(message_id)
    item: dict[str, Any] = {
        "message_id": identity,
        "role": role,
        "content_parts": copy.deepcopy(content_parts)
        if content_parts is not None
        else [{"type": "text", "text": content}],
        "created_at": str(created_at or resident_domain_common.now_iso()),
    }
    if role == "system":
        from management_common.principal.principal_core import message_origin

        item["author_id"] = "portal"
        item["origin"] = message_origin(
            "portal", initiated_by=author if str(author or "").casefold() != "portal" else "",
        )
    elif str(author or "").strip():
        from management_common.principal.principal_core import message_origin

        item["author_id"] = str(author).strip()
        item["origin"] = message_origin(author)
    if role != "user" and str(reply_to_message_id or "").strip():
        item["reply_to_message_id"] = str(reply_to_message_id).strip()
    if isinstance(usage, Mapping) and usage:
        item["usage"] = copy.deepcopy(dict(usage))
    if execution_id:
        item["execution_id"] = str(execution_id)
    return item


def resident_user_message(
    resident_id: str,
    content: str,
    actor: str,
    *,
    message_id: str,
    protocol_input: Mapping[str, Any] | None = None,
    channel: str = "",
    fresh: bool = False,
) -> dict[str, Any]:
    """Build the one durable user Message used by every delivery path."""

    item = build_message(
        "user",
        content,
        actor,
        message_id=message_id,
    )
    from management_common.operation.identity import current_operation_identity
    from management_common.principal.principal_core import message_origin, message_quote

    identity = current_operation_identity()
    if identity is not None:
        if identity.principal.id != actor:
            raise PermissionError("Resident input sender disagrees with authenticated operation")
        item["origin"] = message_origin(actor, initiated_by=identity.initiated_by, channel=channel)
    elif channel:
        item["origin"] = message_origin(actor, channel=channel)
    if not isinstance(protocol_input, Mapping):
        protocol_input = item
    supplied_id = str(protocol_input.get("message_id") or "").strip()
    if supplied_id and supplied_id != message_id:
        raise ValueError("Resident input message_id changed during delivery")
    supplied_role = str(protocol_input.get("role") or "user").strip().casefold()
    if supplied_role != "user":
        raise ValueError("DeliverMessage accepts user messages only")
    parts = protocol_input.get("content_parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("message.content_parts required")
    item["content_parts"] = copy.deepcopy(parts)
    if 'metadata' in protocol_input:
        from management_portal.execution.prompt.business_context import message_metadata
        item['metadata'] = message_metadata(protocol_input['metadata'])
    # Delivery has checked the quote and filled in its author and excerpt (message_quotes.accept).
    quote = message_quote(protocol_input)
    if quote:
        item["quote"] = quote
    if fresh:
        return item
    existing = resident_conversation_stream.get_repository().message(
        resident_id,
        message_id,
    )
    from .conversation_records import restore_replay_signature
    restore_replay_signature(item, existing)
    return item


def persist_failed_execution_message(
    resident_id: str,
    job: dict[str, Any],
    error_message: str,
    runtime_error: dict[str, Any],
    *,
    failed_at: str = "",
) -> dict[str, Any]:
    message_id = resident_execution_work.failed_message_id(job, failed_at=failed_at)
    details = dict(runtime_error) if isinstance(runtime_error, dict) else {}
    if not details:
        details = resident_record_domain.runtime_error_payload(error_message)
    summary = resident_record_domain.runtime_failure_summary(error_message, details)
    item = build_message(
        "system",
        summary,
        message_id=message_id,
        reply_to_message_id=str(job.get("user_message_id") or ""),
        created_at=str(
            failed_at
            or job.get("finished_at")
            or job.get("updated_at")
            or resident_domain_common.now_iso()
        ),
        # The failed turn's Execution: the notice shows what that turn used.
        execution_id=resident_execution_work.submitted_execution_id(job),
    )
    persisted = resident_lifecycle_domain.append_conversation_message(
        resident_id,
        item,
        terminal_notice=True,
    )
    job["failure_message_id"] = message_id
    job["failure_message_persisted_at"] = str(persisted["created_at"])
    return persisted


def portal_command_message(
    result: dict[str, Any],
    actor: str,
    *,
    reply_to_message_id: str = "",
) -> dict[str, Any]:
    reply_to = str(reply_to_message_id or "").strip()
    return build_message(
        "system",
        str(result.get("content") or ""),
        message_id=(
            resident_message_contract.derived_message_identity(
                "portal-command-reply",
                reply_to,
                str(result.get("title") or "Portal command"),
            )
            if reply_to
            else ""
        ),
        reply_to_message_id=reply_to,
    )


def compact_portal_command_message(
    result: dict[str, Any],
    actor: str,
    *,
    reply_to_message_id: str = "",
) -> dict[str, Any]:
    return portal_command_message(
        result,
        actor,
        reply_to_message_id=reply_to_message_id,
    )


def accepted_delivery(resident_id: str, message_id: str, **fields: Any) -> dict[str, Any]:
    """A durable receipt is independent of an eventually published chat snapshot."""
    return {"resident_id": resident_id, "message_id": message_id, "accepted": True, **fields}


def resident_operation_result(
    resident_id: str,
    **fields: Any,
) -> dict[str, Any]:
    projection = resident_conversation_stream.get_repository().current_projection(
        resident_id
    )
    return {
        "resident_id": str(resident_id or "").strip(),
        "state": dict(projection.get("state") or {}),
        "queue": copy.deepcopy(dict(projection.get("queue") or {})),
        "cursor": int(projection.get("cursor") or 0),
        **fields,
    }


def resident_input_control_id(resident_id: object, message_id: object) -> str:
    identity = f"{str(resident_id or '').strip()}:{str(message_id or '').strip()}"
    return f"control-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:24]}"


def submit_active_turn_settings(
    record: dict[str, Any],
    actor_id: str,
    *,
    control_key: str,
    service_tier: str,
    source: str,
) -> dict[str, Any]:
    """Publish a Provider-native speed update to the exact active turn."""


    resident_id = resident_domain_common.record_resident_id(record)
    if not str(control_key or "").strip():
        raise ValueError("active turn settings control_key required")
    control_id = resident_input_control_id(resident_id, f"turn-settings:{control_key}")
    with resident_record_domain.state_lock(resident_id):
        current_record = resident_record_domain.find_resident(resident_id) or record
        job = resident_execution_work.read(current_record)
        if (not resident_execution_work.is_active(job) or job.get("stop_requested_at")
                or job.get("execution_terminal_status") in TERMINAL_STATUSES):
            return {"requested": False, "status": "inactive", "resident_id": resident_id}
        execution_id = resident_execution_work.submitted_execution_id(job)
        item = {"control_id": control_id, "actor": actor_id, "service_tier": str(service_tier or ""),
                "source": source, "created_at": resident_domain_common.now_iso()}
        job["pending_active_turn_settings"] = [item]
        job["updated_at"] = item["created_at"]
        resident_execution_work.write(current_record, job)
    result = {"requested": True, "status": "pending", "resident_id": resident_id,
              "execution_id": execution_id, "control_id": control_id, "source": source}
    if not execution_id:
        result["pending_execution_binding"] = True
        return result

    invariant_locks.defer_until_state_unlock(lambda: result.update(publish_next_turn_control(
        resident_id, execution_id, setting_id=control_id)))
    return result


def publish_next_turn_control(resident_id, execution_id, *, service=None, setting_id=""):
    """Send a specific speed change or resume the next durable control.

    New inputs are owned by send_now_inputs. A restored job can still hold
    pre-cutover controls. Replay them in order with their original identity.
    """
    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        job = resident_execution_work.read(record) if record else {}
        if (not execution_id or resident_execution_work.submitted_execution_id(job) != execution_id
                or not resident_execution_work.is_active(job) or job.get("stop_requested_at")
                or job.get("execution_terminal_status") in TERMINAL_STATUSES):
            return {}
        field = "pending_active_turn_settings"
        if not setting_id and job.get("pending_active_turn_inputs"):
            field = "pending_active_turn_inputs"
        item = next((value for value in job.get(field, ()) if isinstance(value, dict)
                     and (not setting_id or value.get("control_id") == setting_id)), None)
        if not item:
            return {}
        item = copy.deepcopy(item)

    # Keep the service call outside the state lock. A concurrent save may
    # have superseded this setting by the time the acknowledgement arrives.
    try:
        if service is None:
            service = execution_port.service()
        control_id = str(item.get("control_id") or "")
        actor = str(item.get("actor") or "")
        if field == "pending_active_turn_settings":
            delivery = service.update_turn_settings(
                execution_id, actor=actor, service_tier=str(item.get("service_tier") or ""), control_id=control_id)
        else:
            message_id = str(item.get("message_id") or "").strip()
            parts = item.get("input")
            if not message_id or not isinstance(parts, list) or not parts:
                return {}
            delivery = service.append_input(
                execution_id, actor=actor, input=[dict(part) for part in parts if isinstance(part, dict)],
                control_id=control_id or resident_input_control_id(resident_id, message_id),
                source_segment_id=execution_port.input_source_segment_id(resident_id, message_id))
        status = str(delivery.get("status") or "")
        if status not in {"delivered", "pending"}:
            return {"status": "failed", "error": str(delivery.get("error") or "无法提交当前轮控制")}
    except Exception as exc:
        return {"status": "failed", "error": str(exc)}

    with resident_record_domain.state_lock(resident_id):
        record = resident_record_domain.find_resident(resident_id)
        current = resident_execution_work.read(record) if record else {}
        if (resident_execution_work.submitted_execution_id(current) == execution_id
                and item in current.get(field, ())):
            current[field].remove(item)
            if not current[field]:
                current.pop(field)
            current["updated_at"] = resident_domain_common.now_iso()
            resident_execution_work.write(record, current)
    return {"status": status}


def commit_resident_intake_state(
    record: dict[str, Any], next_state: str, *,
    commit_configuration: bool = False, quota_close: bool = False, rejection: bool = False,
) -> dict[str, Any]:
    now = resident_domain_common.now_iso()
    target_id = resident_domain_common.record_resident_id(record)
    repository = resident_conversation_stream.get_repository()
    current_state = repository.published_state(target_id)
    previous_state = "closed" if record.get("intake_open") is False else "open"
    record["updated_at"] = now
    record["intake_transition_id"] = ("quota:rejected:" if rejection else "quota:" if quota_close else "") + secrets.token_hex(16)
    record["intake_open"] = next_state == resident_state.INTAKE_OPEN
    resident_record_domain.save_resident_record(record, commit_configuration=commit_configuration, commit_intake=True)
    if previous_state == "closed" and record["intake_open"]:
        from .. import background_tasks as tasks
        def wake_waiting_work(c):
            waiting = c.execute("SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND place='queue' LIMIT 1",
                                (target_id,)).fetchone()
            # Admission moves the head out of the Mailbox before account binding.
            # The first wake may already have finished while waiting for a route.
            turn = {} if waiting else resident_execution_work.turn_progress(target_id)
            if waiting or (resident_execution_work.is_active(turn) and turn.get("user_message_id")
                           and not resident_execution_work.submitted_execution_id(turn)
                           and not resident_execution_work.is_execution_held(turn)):
                tasks.store.enqueue(c, kind=tasks.RESUME, task_id=record["intake_transition_id"],
                                    subject=target_id, payload={"resident_id": target_id})
            rows = c.execute(f"SELECT task_id FROM {tasks.table()} WHERE kind=%s AND state='queued' "
                             "AND progress->>'waiting_for_steward'='true' AND subject IN (SELECT family_id "
                             "FROM family_residents WHERE resident_id=%s AND role='steward') FOR UPDATE",
                             (tasks.DUTY, target_id)).fetchall()
            for row in rows:
                tasks.store.record(c, tasks.DUTY, row["task_id"], values={"next_attempt_at": tasks.store.NOW},
                                   merge={"progress": {"waiting_for_steward": False}})
        repository.state_store.database.write(wake_waiting_work)
    repository.set_state(target_id, {**current_state, "intake_state": next_state})
    return {
        "resident_id": target_id, "state_domain": resident_state.INTAKE_DOMAIN,
        "field": resident_state.INTAKE_FIELD, "previous_state": previous_state,
        "state": next_state, "intake_state": next_state,
        "changed": previous_state != next_state, "updated_at": now,
    }


def resident_execution_stopped_message_id(job: Mapping[str, Any]) -> str:
    """The identity of the notice that a Job's turn was stopped."""

    turn = str(job.get("user_message_id") or job.get("execution_id") or "")
    expected_execution_id = str(job.get("execution_id") or "")
    # One notice per stopped turn: a message put back in the Mailbox can be
    # stopped again in a later Job (decision_15f7df737ed5).
    return resident_message_contract.derived_message_identity(
        "resident-turn-cancelled", *((turn, expected_execution_id) if expected_execution_id and expected_execution_id != turn else (turn,)),
    )


def is_terminal_notice_intent(intent: Mapping[str, Any]) -> bool:
    if "terminal_notice" in intent:
        return intent["terminal_notice"] is True
    # Before the writer was recorded, only stopped turns put a Portal notice in
    # this outbox. Provider and Harness projections shared the same outbox.
    message = intent["message"]
    return (message.get("role") == "system" and message.get("author_id") == "portal"
            and not message.get("harness_input")
            and message.get("message_id") == resident_execution_stopped_message_id({
                "execution_id": intent["execution_id"],
                "user_message_id": message.get("reply_to_message_id"),
            }))


def resident_execution_stopped_event(
    actor: str,
    job: dict[str, Any],
    *,
    queue_continues: bool = False,
    backend_label: str = "Codex",
) -> dict[str, Any]:
    content = (
        f"{actor} 已停止当前 {backend_label} 运行。"
        if actor else f"当前 {backend_label} 运行已取消。"
    )
    if queue_continues:
        content += "下一条排队消息将继续执行。"
    return build_message(
        "system",
        content,
        message_id=resident_execution_stopped_message_id(job),
        reply_to_message_id=str(job.get("user_message_id") or ""),
        created_at=str(
            job.get("stop_requested_at")
            or job.get("stopped_at")
            or job.get("finished_at")
            or resident_domain_common.now_iso()
        ),
        # A stopped turn still used what it ran: the notice names its
        # Execution, whose usage the Chat shows on it.
        execution_id=resident_execution_work.submitted_execution_id(job),
    )


def _running_turn_prompt(record: Mapping[str, Any], item: Mapping[str, Any]) -> dict[str, Any]:
    """An active turn already has context; inject only the new input."""
    prompt_job = dict(item)
    prompt_job["message"] = str(item.get("effective_message") or item.get("raw_message") or item.get("message") or "")
    prompt = resident_prompt_domain.build_resident_prompt(dict(record), prompt_job)
    media = item.get("input_media") or []
    if media:
        from . import backend as resident_backend
        from management_portal.execution.providers.catalog import AGENT_PROVIDERS
        definition = AGENT_PROVIDERS.get(resident_backend.execution_backend(record))
        route = resident_backend.execution_account(record).get("backend_route_id") or ""
        if definition and not definition.native_image_input(route):
            from .media_domain import with_image_references
            prompt = with_image_references(prompt, [image["source"] for image in media])
            media = []
    return {**item, "message": prompt, "actual_sent_prompt": prompt, "input_media": media}


def _queued_active_turn_input(selected: Mapping[str, Any]) -> list[dict[str, Any]]:
    text = str(
        selected.get("actual_sent_prompt")
        or selected.get("effective_message")
        or selected.get("raw_message")
        or selected.get("message")
        or ""
    ).strip()
    if not text:
        raise ValueError("排队消息没有可插入的内容")
    turn_input: list[dict[str, Any]] = [{"type": "text", "text": text}]
    for media in selected.get("input_media") or []:
        if not isinstance(media, dict) or media.get("media_type") != "image":
            continue
        source = str(media.get("source") or "").strip()
        if not source:
            continue
        if media.get("source_type") == "local_path":
            turn_input.append({"type": "localImage", "path": source})
        elif media.get("source_type") == "url":
            turn_input.append({"type": "image", "url": source})
    return turn_input


def stage_injection(job, selected, actor_id):
    """Persist a fresh control with the input. Provider delivery happens after commit."""
    selected["activation_policy"] = "enqueue_and_trigger"
    selected.pop("injection_failed", None)
    selected["active_turn_input"] = {
        "control_id": f"control-{secrets.token_hex(12)}", "actor": actor_id,
    }
    job["send_now_inputs"] = [*resident_execution_work.send_now_inputs(job), selected]


def inject_queued_input_into_active_turn(
    resident_id: str, actor: str, queue_item_id: str, *, delivered: bool = False,
) -> dict:
    """Durably request injection; prompt preparation and provider IO belong to recovery.

    ``delivered`` is a delivery injecting the input it has just queued: the
    sender needs only to be able to deliver to the Resident, not to read it.
    """
    actor_id = canonical_actor_id(actor)
    message_id = str(queue_item_id or "").strip()
    if not actor_id:
        raise ValueError("需要登录后操作队列")
    if not message_id:
        raise ValueError("queue_item_id required")
    with resident_record_domain.state_lock(resident_id, transactional=False):
        record = resident_record_domain.find_resident_for_admission(resident_id)
        if not record:
            raise KeyError("resident not found")
        if not delivered:
            ensure_resident_visible_to_actor(record, actor_id)
        elif not _resident_deliverable_to_actor(record, actor_id):
            raise KeyError("resident not found")
        # A facade keeps the original member-copy ID after the member merges
        # waiting inputs. Resolve its current Mailbox owner under the same lock
        # as merge/split, rather than requiring callers to use a snapshot's group.
        from . import mailbox as resident_mailbox
        group_id = resident_mailbox.group_of(record, message_id)
        if group_id:
            original_state = resident_conversation_stream.get_repository().input_status(resident_id, message_id)
            if original_state.get("state") == "completed":
                return accepted_delivery(resident_id, message_id, injected=True, already_injected=True)
            if original_state.get("state") in {"failed", "cancelled"}:
                raise ValueError("这条消息已经结束，不能再注入")
            message_id = group_id
        job = resident_execution_work.read(record)
        pending = resident_execution_work.send_now_inputs(job)
        if any(queue_item_matches(item, message_id) for item in pending):
            from ..lifecycle import wake_execution_binding
            invariant_locks.defer_until_state_unlock(lambda: wake_execution_binding(resident_id))
            return accepted_delivery(resident_id, message_id, injected=False,
                                      already_injected=True, delivery_status="pending")
        held = resident_execution_work.is_execution_held(job)
        is_head = str(job.get("user_message_id") or "") == message_id
        if is_head and not held:
            return accepted_delivery(resident_id, message_id, injected=True, already_injected=True)
        queue = resident_execution_work.normalized_queue(job)
        selected = job if is_head and held else next(
            (item for item in queue if queue_item_matches(item, message_id)), None)
        repository = resident_conversation_stream.get_repository()
        try:
            state = repository.input_status(resident_id, message_id)
        except KeyError:
            state = {}
        if state.get("state") == "completed":
            if selected is not None:
                job["queue"] = [item for item in queue if not queue_item_matches(item, message_id)]
                resident_execution_work.write(record, job, delivery_message_id=message_id)
            return accepted_delivery(resident_id, message_id, injected=True, already_injected=True)
        if selected is None:
            raise KeyError("queue item not found")
        active = resident_execution_work.is_active(job)
        if active and not resident_execution_provider.provider_for(record).capabilities.supports_active_turn_input:
            raise ValueError("该 Resident 的执行后端不能在运行中接收新消息；消息保留在队列中按顺序执行")
        if not active or held or resident_execution_work.completion_applied(job) or job.get("stop_requested_at"):
            # A facade's state snapshot can precede completion or a manual
            # intake change. Keep the same input for normal queue admission;
            # never append to a stopping turn or bypass the intake gate.
            if not is_head:
                next_turn = {**selected, "activation_policy": "enqueue_and_trigger"}
                next_turn.pop("active_turn_input", None)
                job["queue"] = [next_turn, *(
                    item for item in queue if not queue_item_matches(item, message_id))]
            job["updated_at"] = resident_domain_common.now_iso()
            resident_execution_work.write(record, job, delivery_message_id=message_id)
            return accepted_delivery(resident_id, message_id, injected=False,
                                      scheduled_next_turn=True, delivery_status="next_turn")
        # Persist one control per admission. Retries reuse that intent, but a
        # refused message can be explicitly sent again, even in the same turn.
        stage_injection(job, selected, actor_id)
        job["queue"] = [item for item in queue if not queue_item_matches(item, message_id)]
        job["updated_at"] = resident_domain_common.now_iso()
        resident_execution_work.write(record, job, delivery_message_id=message_id)
    return accepted_delivery(resident_id, message_id, injected=False, delivery_status="pending")


def _send_now_status(service, record, resident_id, execution_id, item):
    """Only a matching terminal receipt or definite refusal settles an intent."""
    if not execution_id:  # Runner finished before binding, no append possible.
        return "failed"
    control = item["active_turn_input"]
    key = control["control_id"]
    receipt = service.input_control(key, agent_id=resident_id)
    if receipt is None:
        try:
            prepared = _queued_active_turn_input(_running_turn_prompt(record, item))
        except ValueError:
            # Ineligible for an append, still eligible for normal intake.
            return "failed"
        segment = execution_port.input_source_segment_id(resident_id, item["user_message_id"])
        # Preparation can overlap regrouping, withdrawal, Stop or replacement.
        # Read a single committed snapshot before the unlocked idempotent RPC.
        current = resident_execution_work.turn_progress(resident_id)
        if (resident_execution_work.submitted_execution_id(current) != execution_id
                or item not in current.get("send_now_inputs", ())):
            return None
        if current.get("stop_requested_at"):
            return "failed"
        try:
            receipt = service.append_input(
                execution_id, actor=control["actor"], input=prepared,
                control_id=key, source_segment_id=segment,
            )
        except ValueError:
            # Another sender may have registered the same intent meanwhile.
            receipt = service.input_control(key, agent_id=resident_id)
            if receipt is None:
                return "failed"
    if (receipt.get("execution_id") == execution_id and receipt.get("control_id") == key):
        return receipt.get("status")
    return None


def reconcile_queued_turn_inputs(
    resident_id: str, expected_execution_id: str, *, turn_finished: bool = False,
) -> bool:
    """Resolve persisted appends before advancing the queue. Never guess delivery."""
    job = resident_execution_work.turn_progress(resident_id)
    if job.get("execution_id", "") != expected_execution_id:
        return False
    pending = job.get("send_now_inputs")
    if not pending:
        return True
    execution_id = resident_execution_work.submitted_execution_id(job)
    if not execution_id and not turn_finished:
        return False
    record = resident_record_domain.find_resident(resident_id)
    if not record:
        return False
    service = execution_port.service() if execution_id else None
    resolved = True
    for item in pending:
        message_id = item["user_message_id"]
        try:
            status = _send_now_status(service, record, resident_id, execution_id, item)
        except Exception as error:
            print(f"Resident {resident_id} Send now input {message_id} unreconciled: "
                  f"{type(error).__name__}: {error}", file=sys.stderr)
            status = None
        if status not in ("delivered", "failed"):
            resolved = False
            continue
        prepared = (resident_execution_work.prepare_conversation_input(record, item)
                    if status == "delivered" else None)
        with resident_record_domain.state_lock(resident_id, transactional=False):
            identity = resident_record_domain.find_resident_for_admission(resident_id)
            current = resident_execution_work.read(identity) if identity else {}
            if (current.get("execution_id") != expected_execution_id
                    or resident_execution_work.submitted_execution_id(current) != execution_id):
                return False
            dispatched = current.get("send_now_inputs", [])
            if item not in dispatched:
                # A peer may have settled the intent or replaced its contents.
                if any(entry["user_message_id"] == message_id for entry in dispatched):
                    resolved = False
                continue
            dispatched.remove(item)
            if not dispatched:
                current.pop("send_now_inputs")
            now = resident_domain_common.now_iso()
            if status == "delivered":
                from .conversation_messages import PreparedInputChanged
                try:
                    resident_execution_work.materialize_conversation_input(
                        identity, {**item, "dispatched_at": now, "delivery_mode": "inject_active_turn"},
                        activated_at=now, prepared=prepared)
                except PreparedInputChanged:
                    resolved = False
                    continue
                resident_conversation_stream.get_repository().set_input_state(
                    resident_id, message_id, "completed", updated_at=now, accepted_members=item.get("mailbox_members"),
                )
            else:
                next_turn = dict(item)
                next_turn.pop("active_turn_input")
                next_turn["injection_failed"] = True
                current["queue"] = [next_turn, *resident_execution_work.normalized_queue(current)]
            legacy = current.pop("pending_active_turn_inputs", [])
            remaining = [value for value in legacy
                         if value.get("control_id") != item["active_turn_input"]["control_id"]]
            if remaining:
                current["pending_active_turn_inputs"] = remaining
            current["updated_at"] = now
            resident_execution_work.write({**record, **identity}, current)
    return resolved


def withdraw_waiting_inputs(record, job, queue, now, *, message_id=None):
    """End a selected input or the entire locked waiting queue atomically."""
    repository = resident_conversation_stream.get_repository()
    with invariant_locks.resident_conversation_lock(record["resident_id"]):
        keep = []
        for item in queue:
            mid = item["user_message_id"]
            if message_id is not None and mid != message_id:
                keep.append(item)
                continue
            repository.set_input_state(
                record["resident_id"], mid, "cancelled", updated_at=now, accepted_members=item.get("mailbox_members"),
                error={"code": "queue_withdrawn", "message": "等待中的输入已撤回，未送达执行"},
            )
        job["queue"] = keep
        job["updated_at"] = now
        resident_execution_work.write(record, job)
        record["updated_at"] = now
        resident_record_domain.save_resident_record(record)
