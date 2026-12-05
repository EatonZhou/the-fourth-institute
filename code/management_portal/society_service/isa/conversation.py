"""Conversation and context instructions owned by SocietyService (decision_2fe6fd5367fb)."""
from __future__ import annotations

from ..resident.input_constraints import fresh_text_constraints
from management_common.service.shutdown import shutdown_requested
from ..resident import conversation_stream, conversation_tail
from typing import Any, Iterator

from management_portal.hatg.contracts import InstructionError, invalid, before_domain_mutation, not_found
from management_portal.hatg.kernel import Invocation

from .common import domain, lineage_branches, lineage_of_resident, protocol
from ..resident import conversation_records as resident_conversation_records


STREAM_HEARTBEAT_SECONDS = 15.0


def get_deleted_resident_history(inv: Invocation) -> dict[str, Any]:
    from ..resident.deleted_history import read_history

    return read_history(
        inv.argument("resident_id"), inv.caller,
        section=inv.argument("section") or "identity",
        cursor=inv.argument("cursor") or "", limit=inv.argument("limit") or 50,
        ordinal=inv.argument("ordinal"), tool_index=inv.argument("tool_index"),
        expected_hash=inv.argument("expected_hash") or "", tool_item_id=inv.argument("tool_item_id") or "",
    )


def _message_id(inv: Invocation, message: dict[str, Any], resident_id: str) -> str:
    from management_portal.society_service.resident import message_contract as resident_message_contract

    supplied = str(message.get("message_id") or "").strip()
    if supplied:
        return supplied
    if inv.idempotency_key:
        return resident_message_contract.derived_message_identity(
            "isa-deliver", resident_id, inv.caller, inv.idempotency_key,
        )
    return resident_message_contract.message_identity()


def deliver(
    inv: Invocation, resident_id: str, message: dict[str, Any], *, business_ref: str = "", reply_to: str = "",
    prepared: bool = False,
) -> dict[str, Any]:
    from management_portal.society_service import outward_messages; from management_portal.society_service.resident import protocol as resident_protocol

    from management_portal.society_service.workflow import workflow_delivery_policy
    workflow_delivery_policy.require_delivery(resident_id, inv.caller, inv.context)

    body = dict(message)
    role = str(body.get("role") or "user")
    if role != "user":
        raise invalid("message.role 只能是 user")
    body["role"] = "user"
    body["message_id"] = _message_id(inv, body, resident_id)
    payload: dict[str, Any] = {
        "resident_id": resident_id,
        "message": body,
        "activation_policy": inv.argument("activation_policy") or "enqueue_and_trigger",
    }
    context = resident_protocol.ResidentDeliveryContext(
        lineage_id=lineage_of_resident(resident_id),

        business_ref=business_ref,
        channel=inv.context.channel,
        workflow_context=inv.context,
    )
    constraints = inv.argument('execution_constraints')
    if constraints is not None:

        if not fresh_text_constraints(constraints) or inv.argument('context_policy') != 'fresh':
            raise invalid('execution_constraints requires the text_only fresh contract')
        if not body.get('content_parts') or any(not isinstance(part, dict) or part.get('type') != 'text'
                                                for part in body['content_parts']):
            raise invalid('text_only delivery only accepts explicit text parts')
        # Encode the validated delivery profile in the current writer format.
        constraints = {**constraints, "version": 1}
    if inv.argument("context_policy") == "fresh":
        from ..lineage import program_resident_inputs as lineage_program_resident_inputs; from ..resident import conversation_stream as resident_conversation_stream

        if payload["activation_policy"] != "enqueue_and_trigger":
            raise invalid("fresh 上下文只用于独立排队的新任务")
        existing = resident_conversation_stream.get_repository().message(resident_id, body["message_id"])
        if existing and not lineage_program_resident_inputs.delivery_profile(
            context.lineage_id, body["message_id"],
        ).get("isolated"):
            raise invalid("不能将已接收的会话输入改成新上下文任务")
        lineage_program_resident_inputs.record_delivery_profile(
            context.lineage_id, body["message_id"], {"isolated": True, **({'execution_constraints': constraints} if constraints is not None else {})},
        )
    # A Family member sending outside its Family speaks as the facade (decision_44cf587c1721).
    reply_options = {"allow_implicit_reply": False} if prepared else {}
    result = outward_messages.deliver_to_resident(
        payload, inv.caller, delivery_context=context, reply_to=reply_to, **reply_options,
    )
    return {
        **result,
        "resident_id": resident_id,
        "message_id": str(result.get("message_id") or body["message_id"]),
        "input_state": result.get("input_state") or {},
    }


def deliver_to_user(inv: Invocation, user_id: str, message: dict[str, Any]) -> dict[str, Any]:
    """A message to a user stays in the Conversation it is sent from; it starts no work (decision_c524c775e0be)."""

    from management_portal.society_service import outward_messages; from management_portal.society_service.resident import message_contract as resident_message_contract

    if str(message.get("role") or "user") != "user":
        raise invalid("message.role 只能是 user")
    supplied = str(message.get("message_id") or "").strip()
    if supplied:
        message_id = resident_message_contract.message_identity(supplied)
    elif inv.idempotency_key:
        message_id = resident_message_contract.derived_message_identity(
            "isa-deliver", f"user:{user_id}", inv.caller, inv.idempotency_key,
        )
    else:
        message_id = resident_message_contract.message_identity()
    result = outward_messages.deliver_to_user(
        inv.caller, user_id, message.get("content_parts"),
        message_id=message_id, business_ref=inv.argument("business_ref") or "",
    )
    return {**result, "input_state": {}}


def _delivery_message(inv: Invocation, *, user: bool = False) -> dict[str, Any]:
    message = inv.argument("message") or {}
    allowed = {"message_id", "role", "content_parts", "metadata"}
    if not user:
        allowed.add("quote")
    unknown = sorted(set(message) - allowed)
    if unknown:
        raise invalid("message 包含不支持的字段", unknown_fields=unknown)
    return message


def deliver_user_message(inv: Invocation) -> dict[str, Any]:
    return deliver_to_user(inv, inv.argument("user_id"), _delivery_message(inv, user=True))


def prepare_resident_input(inv: Invocation) -> dict[str, Any]:
    from management_portal import permission_system; from management_portal.society_service.workflow import workflow_delivery_policy
    from ..resident import prepared_inputs as resident_prepared_inputs

    resident_id = inv.argument("resident_id")
    message = _delivery_message(inv)
    delivery_arguments = {**inv.call.arguments, "activation_policy": "enqueue_and_trigger"}
    if not permission_system.allows(inv.caller, "DeliverMessage", delivery_arguments):
        raise InstructionError("instruction.forbidden", "缺少向该 Resident 投递的权限")
    workflow_delivery_policy.require_delivery(resident_id, inv.caller, inv.context)
    return resident_prepared_inputs.prepare(
        resident_id, inv.caller, message, context_policy=inv.argument("context_policy"),
        execution_constraints=inv.argument("execution_constraints"), business_ref=inv.argument("business_ref") or "",
    )


def deliver_message(inv: Invocation) -> dict[str, Any]:
    with before_domain_mutation():
        from ..resident import prepared_inputs as resident_prepared_inputs
        from ..resident.prepared_input_admission import direct_delivery

    message = _delivery_message(inv)
    resident_id = inv.argument("resident_id")
    message = {**message, "message_id": _message_id(inv, message, resident_id)}
    business_ref = inv.argument("business_ref") or ""
    from management_portal.hatg.owner_outcomes import delivery_target
    with delivery_target(resident_id, message["message_id"]), resident_prepared_inputs.release(
        resident_id, inv.caller, message, activation_policy=inv.argument("activation_policy") or "enqueue_and_trigger",
        context_policy=inv.argument("context_policy"), execution_constraints=inv.argument("execution_constraints"),
        business_ref=business_ref,
    ) as prepared, direct_delivery(resident_id, message["message_id"], inv.caller):
        result = deliver(inv, resident_id, message, business_ref=business_ref, prepared=prepared)
    from management_portal.hatg.owner_outcomes import confirmed
    confirmed("DeliverMessage", {"resident_id": resident_id}, {k: result[k] for k in ("resident_id", "message_id", "sender_id") if k in result})
    return result


def recover_prepared_delivery(inv: Invocation):
    """An immutable released intent binds this exact payload, recipient and issuer."""
    from ..resident import prepared_inputs
    message = _delivery_message(inv)
    resident_id = inv.argument("resident_id")
    if (inv.argument("activation_policy") or "enqueue_and_trigger") != "enqueue_and_trigger":
        return None
    if not message.get("message_id") and not inv.idempotency_key:
        return None
    message_id = _message_id(inv, message, resident_id)
    intent = prepared_inputs.build_intent(
        resident_id, inv.caller, {**message, "message_id": message_id},
        context_policy=inv.argument("context_policy"), execution_constraints=inv.argument("execution_constraints"),
        business_ref=inv.argument("business_ref") or "",
    )
    receipt = prepared_inputs.released_receipt(intent)
    if receipt is not None:
        return receipt
    if (inv.argument("execution_constraints") or inv.argument("context_policy")
            or set(message) - {"message_id", "role", "content_parts"}):
        return None
    repo = conversation_stream.get_repository()
    key = (resident_id, message_id)
    if key not in repo.input_statuses_by_id([key]):
        return None
    actual = repo.message(*key) or {}
    if (actual.get("role") != "user" or actual.get("author_id") != inv.caller
            or actual.get("content_parts") != message.get("content_parts")
            or repo.message_business_ref(*key) != (inv.argument("business_ref") or "")):
        return None
    return {"resident_id": resident_id, "message_id": message_id}



def reassign_request(inv: Invocation) -> dict[str, Any]:
    from ..family.reassign import reassign_request as reassign

    return reassign(inv.argument("resident_id"), inv.argument("message_id"), inv.argument("member_id"),
                    inv.caller, reason=inv.argument("reason") or "")


def reply_to_facade_message(inv: Invocation) -> dict[str, Any]:
    reply_to = inv.argument("reply_to_message_id")
    if not reply_to:
        raise invalid("reply_to_message_id 不能为空")
    result = deliver(inv, inv.argument("resident_id"), _delivery_message(inv),
                     business_ref=inv.argument("business_ref") or "", reply_to=reply_to)
    return {**result, "status": "replied"}


def relay_request(inv: Invocation) -> dict[str, Any]:
    from ..relay_domain import relay_message as transfer

    return transfer(inv.argument("resident_id"), inv.argument("message_id"), inv.argument("member_id"),
                    inv.caller, continue_previous=inv.argument("continue_previous") is True, reason=inv.argument("reason") or "")


def keep_facade_notice(inv: Invocation) -> dict[str, Any]:
    from ..relay_domain import relay_message as transfer

    return transfer(inv.argument("resident_id"), inv.argument("message_id"), None,
                    inv.caller, notice=True, reason=inv.argument("reason") or "")


def _forwarded_item(caller: str, item: Any) -> dict[str, Any]:
    """One selected message, read with the caller's own permission."""

    from .. import message_forwarding

    return message_forwarding.read_sources(caller, [item])[0]


def _forwarded_items(inv: Invocation) -> list[dict[str, Any]]:
    return [_forwarded_item(inv.caller, item) for item in inv.argument("messages")]


def forward_messages_to_chatroom(inv: Invocation) -> dict[str, Any]:
    chatroom = inv.argument("target_chatroom_id")
    items = _forwarded_items(inv)
    from management_portal.hatg.routing import execute_or_raise

    result = execute_or_raise({
        "instruction": "CreateChatroomMessage",
        "arguments": {
            "chatroom_id": chatroom,
            "content_parts": [{"type": "text", "text": protocol().forward_content(
                items, inv.argument("note") or "", quoted=True,
            )}],
        },
        "idempotency_key": inv.idempotency_key,
    }, inv.context)
    return {**result, "chatroom_id": chatroom, "message_id": result["message"]["message_id"]}


def forward_messages_to_resident(inv: Invocation) -> dict[str, Any]:
    items = _forwarded_items(inv)
    prepared = protocol().prepare_resident_forward(
        {
            "target_resident_id": inv.argument("target_resident_id"),
            "messages": items,
            "message": inv.argument("note") or "",
        },
        inv.caller,
    )
    return deliver(inv, prepared["resident_id"], prepared["message"])


def get_conversation(inv: Invocation) -> dict[str, Any]:
    result = protocol().get_resident_conversation_snapshot(
        inv.argument("resident_id"),
        inv.caller,
        history_limit=int(inv.argument("history_limit") or resident_conversation_records.DEFAULT_HISTORY_LIMIT),
        input_message_id=inv.argument("input_message_id") or "",
        include_inheritance=True,
        include_inherited_context=inv.argument("include_inherited_context") is True,
    )
    if inv.argument("include_context_evidence"):
        from ..resident.context_evidence import read_context_evidence
        result["context_evidence"] = read_context_evidence(inv.argument("resident_id"), inv.caller)
    return _paged(result)


def _paged(page: dict[str, Any]) -> dict[str, Any]:
    """A page in the ISA's paging names: the conversation's ``next_page_token`` is the ``next_cursor``."""
    page = dict(page)
    token = page.pop("next_page_token", "")
    if token:
        page["next_cursor"] = token
    return page


def list_message_attempts(inv: Invocation) -> dict[str, Any]:
    from ..resident.business_history import page

    return _paged(page(inv.argument("resident_id"), inv.caller,
                       cursor=inv.argument("cursor") or "", limit=int(inv.argument("limit") or 50),
                       input_message_id=inv.argument("input_message_id") or ""))


def list_messages(inv: Invocation) -> dict[str, Any]:
    if not inv.argument('cursor'):
        raise invalid('cursor required for raw messages')
    return _paged(protocol().get_conversation_messages(
        inv.argument("resident_id"), inv.caller, inv.argument("cursor"),
        limit=int(inv.argument("limit") or 200),
    ))


def list_input_history(inv: Invocation) -> dict[str, Any]:
    return _paged(protocol().get_input_history(
        inv.argument("resident_id"), inv.caller, inv.argument("cursor") or "",
        limit=int(inv.argument("limit") or 50),
    ))


def get_message(inv: Invocation) -> dict[str, Any]:
    message = protocol().get_resident_message(inv.argument("resident_id"), inv.caller, inv.argument("message_id"))
    if not message:
        raise not_found("消息不存在")
    return {"message": message}


def list_recent_rounds(inv: Invocation) -> dict[str, Any]:
    return protocol().recent_rounds(
        inv.argument("resident_id"), inv.caller,
        sender_id=str(inv.argument("sender_id") or "").strip(),
        before_message_id=str(inv.argument("before_message_id") or "").strip(),
        limit=int(inv.argument("limit") or 3),
    )


def search_messages(inv: Invocation) -> dict[str, Any]:
    return _paged(protocol().search_conversation_messages(
        [str(item).strip().lower() for item in inv.argument("resident_ids") or []],
        inv.caller,
        inv.argument("query"),
        page_token=inv.argument("cursor") or "",
        limit=int(inv.argument("limit") or 50),
    ))


def get_message_artifact(inv: Invocation) -> dict[str, Any]:
    return {"artifact": protocol().get_resident_artifact(inv.argument("resident_id"), inv.caller, inv.argument("artifact_id"))}


def get_conversation_events(inv: Invocation):
    cursor = int(inv.argument("after_cursor") or 0)
    result = protocol().get_resident_events(
        inv.argument("resident_id"), inv.caller, cursor, limit=int(inv.argument("limit") or 500),
        input_message_id=inv.argument("input_message_id") or "")
    high = int(result["cursor"])
    events = result.get("events") or []
    if cursor > high:
        return {"events": [], "cursor": high, "high_watermark": high, "snapshot_required": True}
    return {"events": events, "cursor": int(events[-1]["cursor"]) if events else cursor, "high_watermark": high}


def watch_conversation_events(inv: Invocation) -> Iterator[list[dict[str, Any]]]:
    resident_id = inv.argument("resident_id")
    cursor = int(inv.argument("after_cursor") or 0)
    limit = int(inv.argument("limit") or 500)
    input_message_id = inv.argument("input_message_id") or ""
    tail = conversation_tail.subscribe(resident_id)
    limit = max(1, min(limit, 2000))
    revision = tail.identity_revision
    from .. import watch_state
    clock, identity = watch_state.snapshot(("resident", resident_id))
    initial = True
    while not shutdown_requested():
        # Subscribe before reading. An event committed during the read or
        # while the consumer holds a yielded batch remains visible on resume.
        if not initial and clock.current(identity) and tail.quiet(cursor, revision):
            yield [{"cursor": cursor, "high_watermark": cursor}]
            tail.wait(cursor, revision, STREAM_HEARTBEAT_SECONDS if identity else 4, state=(clock, identity))
            continue
        revision = tail.identity_revision
        identity_changed = not clock.current(identity)
        clock, identity = watch_state.snapshot(("resident", resident_id))
        target = protocol().watch_event_target(resident_id, inv.caller, input_message_id, tail)
        result = None if initial or identity_changed else tail.batch(cursor, limit)
        if result is None:
            # Initial backlog, relay interruption, stale cursor or a slow reader.
            result = conversation_stream.get_repository().events_after(resident_id, cursor, limit=limit)
            tail.verified(int(result["cursor"]), revision)
        result = protocol().project_conversation_events(target, inv.caller, input_message_id, result)
        watermark = int(result["cursor"])
        snapshot_required = cursor > watermark
        events = result.get("events") or []
        if snapshot_required:
            cursor, events = watermark, []
        elif events:
            cursor = int(events[-1]["cursor"])
        initial = False
        yield [*({"cursor": int(event["cursor"]), "event": event} for event in events),
               {"cursor": cursor, "high_watermark": watermark,
                **({"snapshot_required": True} if snapshot_required else {})}]
        if cursor >= watermark:
            tail.wait(cursor, revision, STREAM_HEARTBEAT_SECONDS if identity else 4, state=(clock, identity))



def get_sent_prompt(inv: Invocation) -> dict[str, Any]:
    return {"prompt": protocol().get_actual_sent_prompt(inv.argument("resident_id"), inv.caller, inv.argument("message_id"))}


def get_subagent_run(inv: Invocation) -> dict[str, Any]:
    try:
        run = protocol().get_subagent_run(
            inv.argument("resident_id"), inv.caller, inv.argument("trace_ref"),
            offset=int(inv.argument("offset") or 0), limit=int(inv.argument("limit") or 200),
        )
    except KeyError:
        raise not_found("这个子 agent 没有记录的步骤") from None
    return {"run": run}


def clear_context(inv: Invocation) -> dict[str, Any]:
    return _reset_context(inv, "reject")


def create_context_reset(inv: Invocation) -> dict[str, Any]:
    return _reset_context(inv, "wait")


def _reset_context(inv: Invocation, active_execution_policy: str) -> dict[str, Any]:
    with before_domain_mutation():
        from management_portal.society_service.resident import management_domain as resident_management_domain

    result = resident_management_domain.reset_resident_context(
        inv.argument("resident_id"), inv.caller,
        active_execution_policy=active_execution_policy,
        idempotency_key=inv.idempotency_key or "",
    )
    return {
        **result,
        "cleanup_pending": bool(result.get("cleanup_pending")),
        "operation_id": str(result.get("operation_id") or ""),
    }


def absorb_context(inv: Invocation) -> dict[str, Any]:
    source = inv.argument("source_resident_id")
    target = inv.argument("target_resident_id")
    lineage_id = lineage_of_resident(target)
    result = lineage_branches().absorb_lineage_node_context(
        lineage_id, {"source_resident_id": source, "target_resident_id": target}, inv.caller,
    )
    edge = result.get("edge") if isinstance(result.get("edge"), dict) else {}
    delivery = result.get("delivery") if isinstance(result.get("delivery"), dict) else {}
    if delivery.get("status") == "failed":
        # The absorption relation stays recorded; the delivery itself failed.
        raise InstructionError(
            "instruction.failed", str(delivery.get("error") or "投递给目标 Resident 失败"),
            details={"relation_id": str(edge.get("id") or "")}, commit_state="committed",
        )
    return {
        "source_resident_id": source,
        "target_resident_id": target,
        "relation_id": str(edge.get("id") or ""),
        "message_id": str(delivery.get("target_message_id") or ""),
    }


def list_resident_requests(inv: Invocation) -> dict[str, Any]:
    return {"requests": protocol().list_resident_requests(inv.argument("resident_ids"), inv.caller)}


def get_resident_request(inv: Invocation) -> dict[str, Any]:
    request = protocol().get_resident_request(inv.argument("resident_id"), inv.caller, inv.argument("message_id"))
    return {"request": request, "status": request["status"]}


def answer_resident_request(inv: Invocation) -> dict[str, Any]:
    from ..resident import requests as resident_requests

    return resident_requests.answer(
        inv.argument("resident_id"), inv.caller, inv.argument("message_id"),
        answers=inv.argument("answers"), decision=inv.argument("decision"), content=inv.argument("content"),
    )


def cancel_resident_request(inv: Invocation) -> dict[str, Any]:
    from ..resident import requests as resident_requests

    return resident_requests.cancel(inv.argument("resident_id"), inv.caller, inv.argument("message_id"))


def create_notification(inv: Invocation) -> dict[str, Any]:
    lineage_id = inv.argument("lineage_id") or ""
    payload = {
        "title": inv.argument("title"),
        "message": inv.argument("message"),
        "severity": inv.argument("severity") or "info",
    }
    for name in ("recipients", "notification_id"):
        if inv.argument(name):
            payload[name] = inv.argument(name)
    result = domain().create_lineage_human_notification(lineage_id, payload, inv.caller)
    notification = result.get("notification") if isinstance(result.get("notification"), dict) else {}
    return {
        "notification_id": str(notification.get("id") or result.get("notification_id") or ""),
        "recipients": list(notification.get("recipients") or result.get("recipients") or []),
        "created": bool(result.get("created")),
    }


def request_permission(inv: Invocation) -> dict[str, Any]:
    from ..resident import user_authorization as resident_user_authorization

    return resident_user_authorization.request_permission(
        caller=inv.caller, execution_id=inv.context.execution_id,
        credentials=inv.argument("credentials"),
        message_id=inv.argument("message_id"),
        expires_in_seconds=inv.argument("expires_in_seconds"),
    )


HANDLERS = {
    "RequestPermission": request_permission,
    "RelayRequest": relay_request,
    "KeepFacadeNotice": keep_facade_notice,
    "ReassignRequest": reassign_request,
    "ReplyToFacadeMessage": reply_to_facade_message,
    "DeliverMessage": deliver_message,
    "PrepareResidentInput": prepare_resident_input,
    "DeliverUserMessage": deliver_user_message,
    "ForwardMessagesToResident": forward_messages_to_resident,
    "ForwardMessagesToChatroom": forward_messages_to_chatroom,
    "GetConversation": get_conversation,
    "GetConversationEvents": get_conversation_events,
    "ListMessages": list_messages,
    "ListMessageAttempts": list_message_attempts,
    "ListResidentInputHistory": list_input_history,
    "GetMessage": get_message,
    "ListRecentRounds": list_recent_rounds,
    "SearchResidentMessages": search_messages,
    "GetMessageArtifact": get_message_artifact,
    "GetDeletedResidentHistory": get_deleted_resident_history,
    "GetSentPrompt": get_sent_prompt,
    "GetSubagentRun": get_subagent_run,
    "ClearContext": clear_context,
    "CreateContextReset": create_context_reset,
    "AbsorbContext": absorb_context,
    "ListResidentRequests": list_resident_requests,
    "GetResidentRequest": get_resident_request,
    "AnswerResidentRequest": answer_resident_request,
    "CancelResidentRequest": cancel_resident_request,
    "CreateNotification": create_notification,
}
STREAMS = {"WatchConversationEvents": watch_conversation_events}
