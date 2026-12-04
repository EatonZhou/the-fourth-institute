from __future__ import annotations

from copy import deepcopy


from ...workbench import native
from .roles import BUILTIN, DIRECT_CHAT_DISABLED_REASON, ROLES, _workflow, definitions


class PaperInputIdentityError(ValueError):
    """A completion cannot be associated with its confirmed Paper input."""


class InputConfirmationPending(RuntimeError):
    """The original submission is still uncertain; never submit another input."""


PAPER_INPUT_RECEIPT_SCHEMA = "tfi.paper-resident-input.v1"


def workflow_targets(resident_ids: list[str]) -> list[dict]:
    """Targets governed by Paper's workflow role declarations."""
    from ...workbench.service import get_service
    return [item for item in get_service().store.registered_role_targets(resident_ids)
            if item.get('application') == 'paper']


def receipt_from_resident_handle(handle: dict, *, requested_message_id: str = "") -> dict:
    """Translate the current shared Resident handle into Paper's input receipt."""
    pending = (handle.get("status") in {"assigned", "prepared", "queued", "pending"}
               or handle.get("input_identity_status") == "unconfirmed")
    canonical = str(handle.get("message_id") or "") if not pending else ""
    receipt = {key: str(handle.get(key) or "") for key in (
        "resident_id", "lineage_id", "event_id", "event_source_id", "effect_id", "trigger_path_id",
        "request_id", "instruction_id", "instruction", "idempotency_key",
    )}
    receipt.update({
        "schema": PAPER_INPUT_RECEIPT_SCHEMA,
        "requested_message_id": str(handle.get("requested_message_id") or requested_message_id),
        "planned_message_id": str(handle.get("planned_message_id") or (handle.get("message_id") if pending else "") or ""),
        "input_message_id": canonical,
        "input_identity_status": "delivered" if canonical else "unconfirmed",
        "reply_message_ids": list(handle.get("reply_message_ids") or []),
        "usage_message_id": str(handle.get("usage_message_id") or ""),
    })
    if handle.get("submission_state") == "not_submitted":
        receipt.update(submission_state="not_submitted", submission_reason=str(handle.get("submission_reason") or ""))
        error = handle.get("submission_error") or {}
        receipt["submission_failure_code"] = error.get("code") or handle.get("submission_failure_code") or ""
    return receipt


def input_receipt(receipt: dict) -> dict:
    """Validate and normalize one current Paper input receipt."""
    if (not isinstance(receipt, dict)
            or not all(isinstance(receipt.get(key), str) for key in ("resident_id", "lineage_id", "input_message_id"))
            or ("reply_message_ids" in receipt and not isinstance(receipt["reply_message_ids"], list))):
        raise PaperInputIdentityError("Invalid Paper input receipt fields")
    normalized = {key: str(receipt.get(key) or "") for key in (
        "resident_id", "lineage_id", "event_id", "event_source_id", "effect_id", "trigger_path_id",
        "requested_message_id", "planned_message_id", "input_message_id", "usage_message_id",
        "request_id", "instruction_id", "instruction", "idempotency_key",
    )}
    normalized.update({
        "schema": PAPER_INPUT_RECEIPT_SCHEMA,
        "input_identity_status": "delivered" if normalized["input_message_id"] else "unconfirmed",
        "reply_message_ids": [str(value) for value in receipt.get("reply_message_ids") or [] if str(value)],
    })
    return normalized


def confirm_input(*, actor: str, receipt: dict) -> dict:
    """Recover the canonical input through original Event/Path/ISA reads only."""
    from ...society_service.resident.handoff import resolve_invocation_submission
    from ...society_service.workflow.lineage_workflows import WorkflowFailed
    if receipt.get("submission_state") == "not_submitted":
        raise WorkflowFailed(receipt, {})
    try:
        previous = input_receipt(receipt)
    except PaperInputIdentityError as exc:
        raise InputConfirmationPending("Original submission locator is incomplete; no input was resubmitted") from exc
    if previous["input_message_id"] and previous["resident_id"] and previous["lineage_id"]:
        return previous
    if not previous.get("resident_id") or not any(previous.get(key) for key in
            ("event_id", "trigger_path_id", "instruction_id", "idempotency_key")):
        raise InputConfirmationPending("Original submission locator is incomplete; no input was resubmitted")
    observed = resolve_invocation_submission(actor=actor, handle=previous)
    if observed.get("submission_state") == "not_submitted":
        raise WorkflowFailed({**previous, **observed}, {})
    if observed.get("submission_state") != "submitted" or not observed.get("message_id"):
        raise InputConfirmationPending(observed.get("submission_reason") or "Original input is not yet confirmed")
    return _merge_receipt(previous, receipt_from_resident_handle({
        **observed, "status": "running", "input_identity_status": "delivered",
    }))


def _merge_receipt(previous: dict, current: dict) -> dict:
    for key in ("resident_id", "lineage_id", "input_message_id"):
        if previous.get(key) and current.get(key) and previous[key] != current[key]:
            raise PaperInputIdentityError(f"Paper invocation changed its confirmed {key}")
    merged = {**previous, **{key: value for key, value in current.items() if value not in ("", [])}}
    for key, value in current.items():
        merged.setdefault(key, value)
    if merged.get("input_message_id"):
        merged["input_identity_status"] = "delivered"
    return merged


def _completed_result(result: dict, previous: dict, requested_message_id: str = "") -> dict:
    actual = receipt_from_resident_handle(result, requested_message_id=requested_message_id)
    if not actual["resident_id"] or not actual["input_message_id"]:
        raise PaperInputIdentityError("Paper completion did not return a canonical Resident input identity")
    receipt = _merge_receipt(previous, actual)
    replies, usage_message_id = [], ""
    for message in result.get("messages") or []:
        if not isinstance(message, dict) or message.get("role") != "agent":
            raise PaperInputIdentityError("Paper Resident reply must be a canonical agent message")
        reply_id = str(message.get("message_id") or "")
        if not reply_id:
            raise PaperInputIdentityError("Paper Resident reply is missing its message identity")
        if reply_id == receipt["input_message_id"]:
            raise PaperInputIdentityError("Paper input identity cannot also identify a Resident reply")
        if message.get("reply_to_message_id") != receipt["input_message_id"]:
            raise PaperInputIdentityError("Paper Resident reply does not reference the confirmed input identity")
        if reply_id not in replies:
            replies.append(reply_id)
        if isinstance(message.get("usage"), dict):
            usage_message_id = reply_id
    receipt.update(reply_message_ids=replies, usage_message_id=usage_message_id)
    usage = deepcopy(result.get("usage") or {})
    if usage.get("message_id"):
        usage["usage_reported_message_id"] = usage["message_id"]
    usage.pop("message_id", None)
    usage.update(deepcopy(receipt))
    usage["generation_source"] = {
        **dict(usage.get("generation_source") or {}),
        "resident_id": receipt["resident_id"],
        "input_message_id": receipt["input_message_id"],
        "reply_message_id": usage_message_id,
    }
    projected = {**result}
    projected.pop("message_id", None)
    projected.update({
        "input_message_id": receipt["input_message_id"],
        "reply_message_ids": replies,
        "usage_message_id": usage_message_id,
        "invocation": receipt,
        "usage": usage,
    })
    return projected


def _call(method, options: dict) -> dict:
    from ...society_service.resident.message_contract import message_identity
    options = {**options, 'message_id': options.get('message_id') or message_identity()}
    options = {**options, "prompt": (
        "本次是 Paper 功能任务。业务服务读取本轮最终回复并校验、保存产物。"
        "请在最终回复中直接返回本次要求的完整正文或结构化结果；"
        "不要通过 DeliverMessage 向门面或其他 Resident 交付正文，也不要用完成简报替代产物。"
        "本次交付约定优先于普通成员之间的消息回复方式。\n\n"
        + str(options.get("prompt") or "")
    )}
    from management_common.tasks.store import current_attempt
    from .job_records import effect_guard
    from .agent_materials import TASK_SCOPES, prepare_task_input
    material = None
    material_observer = options.pop('on_material_prepared', None)
    context = dict(options.get('context_refs') or {})
    metadata = dict(options.get('metadata') or {})
    # Calls on public catalogue/text inputs may precede Paper registration.
    # Associate them with the initiating caller's exact server-side input.
    if not any(metadata.get(key) for key in ('paper_id', 'material_subject', 'collector_job_id', 'source_identity')):
        from hashlib import sha256
        metadata['source_identity'] = sha256(options['prompt'].encode()).hexdigest()
    subject = metadata.get('material_subject') or metadata.get('paper_id')
    attempt = options.get('business_ref') or metadata.get('material_attempt')
    if options['resident_scope'] in TASK_SCOPES and subject and attempt:
        with effect_guard():
            full, reference, material = prepare_task_input(actor=options['actor'],scope=options['resident_scope'],
                subject=subject,attempt=attempt,full_prompt=options['prompt'])
        if material_observer:
            material_observer(material['provenance'])
        options = {**options,'prompt':full,'business_ref':attempt,'context_refs':{**context,'structured_reference':reference}}
    if options['resident_scope'] in ROLES:
        from .business_history import build
        options['metadata'] = {**metadata, 'business_context': build(
            scope=options['resident_scope'], actor=options['actor'], metadata=metadata,
            message_id=options['message_id'], business_ref=options.get('business_ref', ''), material=material)}
    requested = str(options.get("message_id") or "")
    assigned, submitted = options.get("on_assigned"), options.get("on_submitted")
    latest: dict = {}

    def remember(handle: dict, *, assignment: bool = False) -> None:
        nonlocal latest
        incoming = {**handle, "input_identity_status": "unconfirmed"} if assignment else handle
        latest = _merge_receipt(latest, receipt_from_resident_handle(incoming, requested_message_id=requested))
        callback = assigned if assignment else submitted
        if callback:
            callback(deepcopy(latest))

    if current_attempt() is not None:
        options["submission_guard"] = effect_guard
    result = method("paper", workflow=_workflow(options["resident_scope"]), **{
        **options, "on_assigned": lambda handle: remember(handle, assignment=True), "on_submitted": remember,
    })
    result = _completed_result(result, latest, requested)
    if material:
        result['usage'] = {**(result.get('usage') or {}),'material_snapshot':material['provenance']}
    # Idempotent metadata reconciliation, not a second delivery. This also carries
    # the final reply/usage identities that were unavailable at submission time.
    if submitted:
        submitted(deepcopy(result["invocation"]))
    return result


def turn(*, cwd: str = "", **options) -> dict:
    """Deliver one task to the role Resident bound to ``resident_scope`` and wait for its reply.

    The bound Resident runs the task with its own Provider, model and
    settings; Paper sends only the task and its correlation.
    """
    return _call(native.turn, {**options, "cwd": cwd})


def resume(*, on_submitted=None, receipt: dict | None = None, **options) -> dict:
    from ...society_service.resident.handoff import resume_and_wait

    if not receipt:
        raise PaperInputIdentityError("Paper cannot resume an unconfirmed input identity")
    previous = input_receipt(receipt)
    if not all(previous[key] for key in ("resident_id", "lineage_id", "input_message_id")):
        raise PaperInputIdentityError("Paper cannot resume an unconfirmed input identity")
    if str(options.get("message_id") or "") != previous["input_message_id"]:
        raise PaperInputIdentityError("Paper resume message_id does not match its confirmed input_message_id")
    for key in ("resident_id", "lineage_id"):
        if options.get(key) != previous[key]:
            raise PaperInputIdentityError(f"Paper resume {key} does not match the confirmed input")
    result = _completed_result(resume_and_wait(**options), previous)
    if on_submitted:
        on_submitted(deepcopy(result["invocation"]))
    return result
