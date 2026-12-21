"""Resident domain responsibilities: intake."""
from __future__ import annotations
from contextlib import contextmanager

from .quota_account_routes import _resident_quota_account_resolver
from management_common.terminal_status import TERMINAL_STATUSES
from ..lineage import message_events as lineage_message_events
from ..family import chat_storage as family_chat_storage
from ..family import facade as family_facade; from .. import invariant_locks, message_quotes; from . import backend as resident_backend, conversation_stream as resident_conversation_stream, execution_provider as resident_execution_provider, held_infos as resident_held_infos, input_scope as resident_input_scope, intake_admission as resident_intake_admission, execution_work as resident_execution_work, lineage as resident_lineage, message_contract as resident_message_contract, prepared_input_admission as resident_prepared_input_admission, state as resident_state, record_domain as resident_record_domain, prompt_domain as resident_prompt_domain, input_queue_domain as resident_input_queue_domain, lifecycle_domain as resident_lifecycle_domain, media_domain as resident_media_domain, runtime_domain as resident_runtime_domain, session_backend_domain as resident_session_backend_domain
from ..domain_ports import execution_port, resident_domain_port
from .access import resident_deliverable_to_actor as _resident_deliverable_to_actor, resident_visible_to_actor as _resident_visible_to_actor
from management_common.actor_identity import canonical_actor_id
from management_common.skill_paths import normalize_additional_skills
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
import copy
import hashlib
from management_portal.execution import slash_commands
from management_portal.society_service.shared import agent_context_selection
import secrets

from . import domain_common as resident_domain_common


@dataclass(frozen=True)
class ActivationPolicy:
    """What an input's ``activation_policy`` asks of intake, decided once per input.

    An input that starts a turn is work of its own; only such an input may be
    a slash command or answer questions.  One that joins the active turn
    steers the turn running now.  An info waits to be shown with the next
    request and never starts a turn.
    """

    name: str
    starts_turn: bool = False
    joins_active_turn: bool = False
    waits_as_info: bool = False


ACTIVATION_POLICIES = {
    "enqueue_and_trigger": ActivationPolicy("enqueue_and_trigger", starts_turn=True),
    "inject_active_turn": ActivationPolicy("inject_active_turn", joins_active_turn=True),
    "attach_to_next": ActivationPolicy("attach_to_next", waits_as_info=True),
}


@dataclass(frozen=True)
class InputRelay:
    """The facade message a Family Router delivery relays; ``source`` is None for any other input."""

    source: tuple[str, str] | None = None
    delegated: bool = False
    sender: str = ""


@dataclass(frozen=True)
class ResidentInput:
    """One input as intake admits it: what was sent, by whom, and how it becomes work."""

    resident_id: str
    actor_id: str
    message: str
    message_id: str
    activation: ActivationPolicy
    isolated: bool
    context_refs: object
    working_directory: str
    runtime_context: str
    additional_skills: list[str]
    # Whether runtime context or skills came with the input, before normalization.
    sent_options: bool
    lineage_id: str
    input_media: object
    protocol_input: Mapping[str, Any] | None
    business_ref: str
    relay: InputRelay
    speaking_member: str
    reply_source_message_id: str = ""
    quote: Mapping[str, Any] | None = None
    channel: str = ""

    @property
    def runs_commands(self) -> bool:
        """Slash commands are answered for an input that starts a turn, unless it is an authorized invocation's."""
        return self.activation.starts_turn and not self.isolated

    @property
    def only_content(self) -> bool:
        """Whether the input carries nothing but its message, as an info must."""
        return not (self.context_refs or self.input_media or self.sent_options)

    @property
    def reader(self) -> str:
        """Whose access reads what the input refers to at a facade.

        A Family's message out goes as its facade, but its attachments and
        references are the member's: they are read with the member's own access.
        """
        return self.speaking_member or self.actor_id

    @property
    def attachment_actor(self) -> str:
        """Whose access reads the attachments and references of an input that is queued."""
        return self.relay.sender or self.speaking_member or self.actor_id

    @property
    def requested_quote(self) -> object:
        return self.protocol_input.get("quote") if isinstance(self.protocol_input, Mapping) else None

    def user_message(self, resident_id: str, file_references=None, *, fresh=False) -> dict[str, Any]:
        channel = self.channel
        if self.relay.delegated and self.relay.source:
            source = resident_conversation_stream.get_repository().message(*self.relay.source)
            channel = ((source or {}).get("origin", {}).get("channel") or {}).get("kind", "")
        item = resident_input_queue_domain.resident_user_message(
            resident_id, self.message, self.actor_id,
            message_id=self.message_id, protocol_input=self.protocol_input, channel=channel, fresh=fresh,
        )
        # Legacy callers supply media beside the envelope. Pass it to the same
        # acceptance boundary; validation/preparation must never consume it.
        if self.input_media:
            item['input_media'] = self.input_media
        if file_references:
            item['file_references'] = file_references
        return item

    def with_business_ref(self, item: dict[str, Any]) -> dict[str, Any]:
        if self.business_ref:
            item["business_ref"] = str(self.business_ref).strip()[:500]
        return item


@dataclass(frozen=True)
class _PreparedInput:
    """What an input to be queued resolves outside the state lock."""

    # A message, unlike a slash command, is accepted together with the Job
    # that carries it (resident_execution_work.admit); its receipt reads that.
    deferred_delivery: bool
    environment: dict[str, Any] | None
    cwd: Path | None
    context_refs: dict[str, Any]
    input_media: list[dict[str, Any]]
    provider_input: str
    file_references: dict[str, str]
    goal_command: dict[str, Any]
    last_user_message: str


def existing_resident_delivery(
    resident_id: str,
    message: Mapping[str, Any],
    *,
    bound_job: Mapping[str, Any] | None = None,
    require_execution_binding: bool = False,
    restore_signature: bool = False,
) -> bool:
    """Validate an idempotent retry and reject incomplete intake commits."""

    repository = resident_conversation_stream.get_repository()
    message_id = str(message.get("message_id") or "").strip()
    if not repository.validate_delivery(resident_id, message, restore_signature=restore_signature):
        try:
            previous_input_state = repository.input_status(resident_id, message_id)
        except KeyError:
            previous_input_state = {}
        if str(previous_input_state.get("state") or "") in TERMINAL_STATUSES:
            return True
        job = dict(bound_job or {})
        queued = resident_execution_work.input_location(resident_id, message_id, job)
        if queued is None:
            return False
        stored = queued.get("input_message")
        if not isinstance(stored, Mapping):
            return False
        for field in ("message_id", "role", "author_id", "content_parts"):
            if stored.get(field) != message.get(field):
                raise resident_message_contract.MessageIdentityConflict("Resident input changed during idempotent retry")
        queued_message = copy.deepcopy(dict(stored))

        def repair_queued_input() -> None:
            resident_lifecycle_domain.accept_resident_user_message(resident_id, queued_message)
            record = resident_record_domain.find_resident(resident_id)
            if record:
                resident_execution_work.project_latest_conversation_state(record, job)

        repair_queued_input()
        return True
    if not require_execution_binding:
        return True
    try:
        input_state = repository.input_status(resident_id, message_id)
    except KeyError:
        input_state = {}
    if str(input_state.get("state") or "") in TERMINAL_STATUSES:
        return True
    job = dict(bound_job or {})
    return resident_execution_work.input_location(resident_id, message_id, job) is not None


def _persist_synchronous_command_exchange(
    resident_id: str,
    actor: str,
    content: str,
    message_id: str,
    result: dict[str, Any],
    *,
    user_message: Mapping[str, Any] | None = None,
) -> None:
    persisted_user_message = resident_lifecycle_domain.persist_resident_user_message(
        resident_id,
        dict(user_message) if isinstance(user_message, Mapping) else resident_input_queue_domain.build_message(
            "user", content, actor, message_id=message_id
        ),
    )
    input_message_id = str(persisted_user_message.get("message_id") or message_id)
    resident_lifecycle_domain.append_conversation_message(
        resident_id,
        resident_input_queue_domain.portal_command_message(
            result,
            actor,
            reply_to_message_id=input_message_id,
        ),
        terminal_notice=True,
    )
    resident_conversation_stream.get_repository().set_input_state(
        resident_id,
        input_message_id,
        "completed",
    )


def _queue_resident_compaction(
    record: dict[str, Any],
    request: ResidentInput,
    *,
    user_message: Mapping[str, Any] | None = None,
) -> None:
    now = resident_domain_common.now_iso()
    resident_id = resident_domain_common.record_resident_id(record)
    actor_id, message_id = request.actor_id, request.message_id
    session_id = resident_backend.record_session_id(record)
    running = resident_execution_work.read(record)
    if not resident_execution_work.is_active(running):
        running = {"queue": running.get("queue", [])} if running.get("queue") or record.get("intake_open") is False else {}
    user_item = (
        dict(user_message)
        if isinstance(user_message, Mapping)
        else resident_input_queue_domain.build_message("user", "/compact", actor_id, message_id=message_id)
    )
    input_message_id = str(user_item.get("message_id") or message_id)
    item = resident_execution_work.new_compact_item(
        actor_id,
        session_id,
        "Resident Session",
        now,
        input_message_id,
    )
    item["input_message"] = copy.deepcopy(user_item)
    if running:
        queue = resident_execution_work.normalized_queue(running)
        queue.append(item)
        running["queue"] = queue
        running["updated_at"] = now
        with _input_commit(request):
            resident_execution_work.write(record, running)
            resident_lifecycle_domain.mark_resident_input_queued(resident_id, user_item)
        record["updated_at"] = now
        resident_record_domain.save_resident_record(record)
        return
    job = {
        **item,
        "execution_id": f"execution-{secrets.token_hex(12)}",
        "started_at": now,
        "updated_at": now,
        "error": "",
        "queue": [],
    }
    with _input_commit(request):
        resident_execution_work.write(record, job)
    record["session_state"] = resident_record_domain.record_backend_session_state(record)
    record["updated_at"] = now
    resident_record_domain.save_resident_record(record)


def _context_refs_include_image(value: object) -> bool:
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key).lower()
            text = str(item).lower() if isinstance(item, str) else ""
            if name in {"mime", "mime_type", "content_type"} and text.startswith("image/"):
                return True
            if name in {"path", "file_path", "name", "filename", "url"} and any(
                text.split("?", 1)[0].endswith(suffix) for suffix in resident_domain_common.RESIDENT_IMAGE_SUFFIXES
            ):
                return True
            if _context_refs_include_image(item):
                return True
    elif isinstance(value, list):
        return any(_context_refs_include_image(item) for item in value)
    return False


def _ensure_backend_accepts_context_refs(record: dict[str, Any], context_refs: object) -> None:
    if not resident_execution_provider.accepts_images(resident_execution_provider.provider_for(record).capabilities) and _context_refs_include_image(context_refs):
        raise ValueError("该执行后端无法读取图片引用")


def _resident_message_cwd(
    record: dict[str, Any],
    working_directory: object,
) -> Path:
    raw = str(working_directory or "").strip()
    default = resident_runtime_domain.resident_working_directory(record)
    if not raw:
        return default
    path = Path(raw).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("Resident 工作目录必须是已存在的绝对目录")
    resolved = path.resolve(strict=False)
    allowed_roots = {
        Path(str(item.get("path") or "")).expanduser().resolve(strict=False)
        for item in resident_record_domain.resident_workspace_roots(record)
        if str(item.get("path") or "").strip()
    }
    if resolved not in allowed_roots:
        raise PermissionError("Resident 工作目录必须是已绑定的 Workspace")
    return resolved


def _resident_message_delivery_result(
    resident_id: str = "",
    message_id: str = "",
) -> dict[str, Any]:
    repository = resident_conversation_stream.get_repository()
    clean_message_id = str(message_id or "").strip()
    if not clean_message_id:
        raise ValueError("Resident delivery acknowledgement requires message_id")
    projection = repository.current_projection(resident_id)
    stored_message = repository.message(resident_id, clean_message_id)
    result = {
        "resident_id": str(resident_id or "").strip(),
        "message_id": clean_message_id,
        "state": dict(projection.get("state") or {}),
        "queue": copy.deepcopy(dict(projection.get("queue") or {})),
        "cursor": int(projection.get("cursor") or 0),
    }
    if stored_message is not None:
        # Admission may move the input between Mailbox and Chat while the receipt is built.
        # The first read already decoded the public message; do not race a second lookup.
        result["message"] = stored_message
    try:
        result["input_state"] = repository.input_state(
            resident_id,
            clean_message_id,
        )
    except KeyError:
        pass
    return result


def _save_admission_observations(record: Mapping[str, Any]) -> None:
    """Admission changes only these observations, never identity or Workspace."""
    from .catalog import get_catalog

    observations = (resident_record_domain.record_backend_session_state(record), "last_error" in record, record.get("last_error"))

    def write(connection):
        connection.execute("""
            WITH touched AS (
                UPDATE residents SET updated_at=%s WHERE resident_id=%s RETURNING resident_id
            )
            UPDATE resident_sessions AS session SET session_state=%s,
                last_error=CASE WHEN %s THEN %s ELSE session.last_error END
            FROM touched WHERE session.resident_id=touched.resident_id AND (session_state IS DISTINCT FROM %s OR
                (%s AND last_error IS DISTINCT FROM %s))
        """, (record["updated_at"], record["resident_id"], *observations, *observations))
    get_catalog().state_store.database.write(write)






def _require_execution_account(
    account_id: str,
    accounts: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    for account in accounts:
        if account["account_id"] == account_id:
            return dict(account)
    raise ValueError("Unknown Execution account")


@resident_lineage.access_snapshot_scope()
def get_account_resident_summary(account_id: str, actor: str, account_scope: str = "execution") -> dict[str, Any]:
    operator = canonical_actor_id(actor)
    if not operator:
        raise PermissionError("需要登录后查看账号节点详情")
    account_id = str(account_id or "").strip()
    if not account_id:
        raise ValueError("account_id required")
    accounts = execution_port.service().accounts().get("accounts", [])
    if account_scope == "model_api":
        selected_accounts = {item["account_id"] for item in accounts if item.get("billing_account_id") == account_id}
        if not selected_accounts:
            raise ValueError("Unknown Model API account")
    elif account_scope == "execution":
        _require_execution_account(account_id, accounts)
        selected_accounts = {account_id}
    else:
        raise ValueError("Unknown account scope")
    resolve_account = _resident_quota_account_resolver(accounts)
    # Only the Residents the caller can read (GetResident) are counted, whoever the caller is.
    residents = [
        record for record in resident_lineage.all()
        if isinstance(record, dict) and _resident_visible_to_actor(record, operator)
    ]
    bindings = resident_backend.session_routes_for_bindings([
        resident_backend.execution_binding_id(record) for record in residents
    ])
    selected = [
        record for record in residents
        if resolve_account(
            record,
            bindings.get(resident_backend.execution_binding_id(record)) or {},
        ) in selected_accounts
    ]
    snapshots = resident_conversation_stream.get_repository().state_snapshots([
        resident_domain_common.record_resident_id(record) for record in selected
    ])
    intake = {"open": 0, "closed": 0, "unknown": 0}
    # The page opens or closes these with SetIntakeOpen resident_ids.
    intake_ids: dict[str, list[str]] = {"open": [], "closed": []}
    work = {"idle": 0, "queued": 0, "running": 0, "stopping": 0, "unknown": 0}
    latest_input = {"failed": 0, "cancelled": 0}
    from management_portal.execution.accounts.quota import threshold_release_applies
    import time
    now = time.time()
    quotas = {item["account_id"]: item.get("quota_reserve") or {} for item in accounts}
    queued_messages = no_session = exempt = 0
    for record in selected:
        snapshot = snapshots.get(resident_domain_common.record_resident_id(record)) or {}
        state = snapshot.get("state") or {}
        intake_state = state.get("intake_state", "unknown")
        if intake_state == "closed":
            intake["closed"] += 1
        else:
            intake[intake_state if intake_state == "open" else "unknown"] += 1
        if intake_state in intake_ids:
            intake_ids[intake_state].append(resident_domain_common.record_resident_id(record))
        work_state = state.get("work_state", "unknown")
        work[work_state if work_state in work else "unknown"] += 1
        queued_messages += max(0, int(state.get("queued_count") or 0))
        last_state = (snapshot.get("latest_input_state") or {}).get("state")
        if last_state in latest_input:
            latest_input[last_state] += 1
        binding = bindings.get(resident_backend.execution_binding_id(record)) or {}
        no_session += int(not binding.get("backend_session_id"))
        policy = resident_record_domain.resident_quota_override(record)
        aid = resolve_account(record, binding)
        exempt += int(threshold_release_applies(policy, aid, quotas.get(aid, {}), now)
                      or bool(policy.get("enabled") and (policy.get("credits_scope") or {}).get("account_id") == aid))
    quota = next(
        (
            item.get("quota_reserve")
            for item in accounts
            if item["account_id"] == account_id
        ),
        None,
    ) or {"status": "unknown"}
    return {
        "account_id": account_id, "account_scope": account_scope, "observed_at": resident_domain_common.now_iso(),
        "scope": "visible", "total": len(selected),
        "intake": intake, "open_resident_ids": intake_ids["open"], "closed_resident_ids": intake_ids["closed"],
        "work": work, "latest_input": latest_input,
        "queued_messages": queued_messages, "without_session": no_session,
        "quota_exempt": exempt, "quota": quota,
    }


@resident_lineage.access_snapshot_scope()
def persist_resident_input(
    resident_id: str,
    actor: str,
    content: str,
    context_refs: object = None,
    working_directory: str = "",
    runtime_context: str = "",
    additional_skills: object = (),
    activation_policy: str = "enqueue_and_trigger",
    lineage_id: str = "",
    input_media: object = None,
    message_id: str = "",
    protocol_input: Mapping[str, Any] | None = None,
    business_ref: str = "",
    reply_source_message_id: str = "",
    channel: str = "",
) -> dict:
    """Admit one input to the Resident and make it the work its activation policy asks for."""
    request = _input_request(
        resident_id, actor, content, context_refs, working_directory, runtime_context,
        additional_skills, activation_policy, lineage_id, input_media, message_id,
        protocol_input, business_ref, reply_source_message_id, channel,
    )
    return _admit_input(request)


def preflight_resident_input(resident_id: str, actor: str, envelope: Mapping[str, Any], *, business_ref: str = "") -> dict:
    """Validate a prospective delivery and return its authored envelope without admitting it.

    Identity, quote, parsing and capability rules are shared with admission.
    File staging, session creation, queue writes and model calls are deferred
    to real intake; observations here never promise subsequent acceptance.
    """
    resident_message_contract.validate_delivery_message(envelope)
    content, media, refs, runtime, skills, cwd = resident_message_contract.input_parts(envelope)
    request = _input_request(
        resident_id, actor, content, refs, cwd, runtime, skills, "enqueue_and_trigger",
        "", media, str(envelope.get("message_id") or ""),
        envelope, business_ref, "", None, preflight=True,
    )
    record = _deliverable_record(request)
    _require_supported_input(request, resident_execution_provider.provider_for(record).capabilities)
    _ensure_backend_accepts_context_refs(record, request.context_refs)
    candidate = request.with_business_ref(request.user_message(resident_id, fresh=True))
    repository = resident_conversation_stream.get_repository()
    if repository.validate_delivery(resident_id, candidate, restore_signature=True):
        if repository.message_business_ref(resident_id, request.message_id) != business_ref:
            raise resident_message_contract.MessageIdentityConflict("Resident input belongs to another business record")
    return candidate


def _input_request(
    resident_id, actor, content, context_refs, working_directory, runtime_context,
    additional_skills, activation_policy, lineage_id, input_media, message_id,
    protocol_input, business_ref, reply_source_message_id, channel="", *, preflight=False,
) -> ResidentInput:
    """The normalized request shared by read-only preflight and durable intake."""
    from ..outward_messages import speaking_for
    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后发送")
    message = str(content or "")
    if not message.strip():
        raise ValueError("content required")
    if protocol_input is None and isinstance(input_media, (list, tuple)) and input_media:
        # Adapt callers of the text+media API once, at the input boundary.
        # Attachments without an insertion position follow the supplied text.
        parts = [{"type": "text", "text": message}]
        for raw in input_media:
            if not isinstance(raw, Mapping):
                raise ValueError("input_media item must be an object")
            part = dict(raw)
            part.setdefault("type", part.get("media_type") or part.get("kind") or "image")
            parts.append(part)
        protocol_input = {"content_parts": parts}
        message, input_media, *_ = resident_message_contract.input_parts(protocol_input)
    message_id = resident_message_contract.message_identity(message_id)
    activation = ACTIVATION_POLICIES[resident_message_contract.activation_policy(activation_policy)]
    scope, intent = resident_prepared_input_admission.admission_identity(resident_id, message_id)
    isolated = resident_input_scope.permitted(scope, actor_id, resident_id)
    if isolated:
        _check_isolated_input(scope["profile"], message, activation, carries_more=bool(
            context_refs or input_media or working_directory or runtime_context or additional_skills
        ))
    # Keyword arguments are evaluated in order: normalization precedes the relay checks.
    request = ResidentInput(
        resident_id=resident_id, actor_id=actor_id, message=message, message_id=message_id,
        activation=activation, isolated=isolated, context_refs=context_refs, working_directory=working_directory,
        runtime_context=resident_prompt_domain.normalized_runtime_context(runtime_context),
        additional_skills=normalize_additional_skills(additional_skills),
        sent_options=bool(runtime_context or additional_skills),
        lineage_id=lineage_id, input_media=input_media, protocol_input=protocol_input, business_ref=business_ref,
        relay=_input_relay(business_ref, actor_id, resident_id, protocol_input),
        speaking_member=speaking_for(actor_id),
        reply_source_message_id=reply_source_message_id,
        channel=channel,
    )
    resident_prepared_input_admission.check_authored_input(
        resident_id, message_id, request.reader, protocol_input,
        business_ref=business_ref, automatic_quote=bool(reply_source_message_id),
    )
    if not preflight:
        resident_prepared_input_admission.check_admission(
            intent, resident_id, message_id, request.reader, activation_policy=activation.name,
            relay_source=_accepted_relay_source(request),
        )
    # A request may quote one message of this Conversation; an info carries
    # only what it says.  The quote is checked and filled in once, here.
    if request.requested_quote not in (None, {}) and (activation.waits_as_info or isolated):
        raise ValueError("info 消息和授权调用的输入不带引用")
    from management_common.async_questions import answered_set
    # Quote permissions and facade question answers require current identity;
    # an unquoted input needs only its address here. Admission independently
    # checks the fresh identity and permissions under the commit boundary.
    from management_common.resident_handoff_cards import selected_card
    needs_quote_identity = request.requested_quote not in (None, {}) or answered_set(protocol_input) or selected_card(protocol_input)
    quote_record = ((resident_record_domain.find_resident_for_admission(resident_id) or {})
                    if needs_quote_identity else {})
    quote_record = {"resident_id": resident_id, **quote_record}
    request = _with_accepted_quote(request, quote_record)
    if request.relay.sender and request.relay.source:
        from ..family import continuation as family_continuation
        background = family_continuation.background(request.relay.source)
        if background:
            request = replace(request, runtime_context=resident_prompt_domain.normalized_runtime_context(
                '\n\n'.join(part for part in (request.runtime_context, background) if part)))
    return request


def _check_isolated_input(
    profile: Mapping[str, Any], message: str, activation: ActivationPolicy, *, carries_more: bool,
) -> None:
    """An authorized invocation's input is exactly the message the invocation authorized."""

    if activation.joins_active_turn:
        raise ValueError("Isolated input cannot join another active turn")
    if hashlib.sha256(message.encode()).hexdigest() != profile["input_sha256"]:
        raise ValueError("Resident input differs from its authorized invocation")
    if carries_more:
        raise ValueError("Isolated input context must be contained in the authorized message")


def _input_relay(
    business_ref: str, actor_id: str, resident_id: str, protocol_input: Mapping[str, Any] | None,
) -> InputRelay:
    # A Family Router delivery carries the facade message it relays; the
    # facade message authorizes delivery to members of that Family.
    source = family_facade.validate_relay(business_ref, actor_id) if business_ref else None
    delegated = family_facade.relay_delegates(source, resident_id)
    # A relay that carries its facade message unchanged reads that message's
    # attachments and references with its sender's access, as the facade
    # checked them on arrival; anything else is read with the relayer's own.
    sender = family_facade.relay_sender(source, protocol_input) if delegated else ""
    return InputRelay(source=source, delegated=delegated, sender=sender)


def _with_accepted_quote(request: ResidentInput, quote_record: Mapping[str, Any]) -> ResidentInput:
    requested_quote = request.requested_quote
    protocol_input = request.protocol_input
    if requested_quote in (None, {}) and request.relay.source is None:
        from management_common.async_questions import answered_set
        from management_common.resident_handoff_cards import selected_card

        # An answer to a member's questions shown on a facade quotes them, so
        # it goes straight back to that member (family_facade.quoted_member).
        asked_in = (selected_card(protocol_input) or {}).get("source_message_id") or (answered_set(protocol_input) if family_facade.is_facade(quote_record) else "")
        if asked_in and message_quotes.quote_of(quote_record, asked_in):
            requested_quote = {"message_id": asked_in}
    quote = message_quotes.accept(
        quote_record, requested_quote, reader=request.reader, message_id=request.message_id,
        relay_source=request.relay.source if request.relay.delegated else None,
        reply_source_message_id=request.reply_source_message_id,
    )
    if isinstance(protocol_input, Mapping) and (quote or "quote" in protocol_input):
        protocol_input = {**{key: value for key, value in protocol_input.items() if key != "quote"},
                          **({"quote": quote} if quote else {})}
    return replace(request, protocol_input=protocol_input, quote=quote)


def _admit_input(request: ResidentInput) -> dict[str, Any]:
    """Admit the input under the Resident's state lock; then queue it."""

    has_media = bool(request.input_media or resident_media_domain.RESIDENT_IMAGE_MARKER_RE.search(request.message))
    environment = _execution_environment(request, has_media)
    resident_id, message_id = request.resident_id, request.message_id
    with resident_intake_admission.scope(resident_id, message_id), resident_record_domain.state_lock(resident_id, transactional=False):
        record = _deliverable_record(request)
        request = _with_question_answer(request, record)
        if (not request.relay.sender
                and resident_prepared_input_admission.releasing_approval(message_id) is None
                and resident_prepared_input_admission.approval_for(resident_id, request.protocol_input) is not None
                and not existing_resident_delivery(resident_id, request.with_business_ref(request.user_message(resident_id)))):
            raise ValueError("同意权限请求时必须先准备回答并暂存批准的全部凭证")
        from . import handoff_selection as resident_handoff_selection
        resident_handoff_selection.prepare(record, request.protocol_input,
            resident_conversation_stream.get_repository(),
            relay_source=request.relay.source if request.relay.sender else None)
        if family_facade.is_facade(record):
            return _deliver_to_facade(request, record, environment)
        if request.activation.waits_as_info:
            return _hold_info(request, record)
        capabilities = resident_execution_provider.provider_for(record).capabilities
        if request.activation.joins_active_turn and _already_in_active_turn(request, record, capabilities):
            return _receipt(request)
        _require_supported_input(request, capabilities)
        # Local text preparation has no external work. Keep the admission
        # snapshot until commit. Resource resolution and quota recovery must
        # still release the state lock and revalidate on return.
        if (environment is None and not request.context_refs and not request.relay.sender
                and not has_media and not request.working_directory and not request.message.lstrip().startswith("/")
                and record.get("intake_open", True) and request.activation.starts_turn):
            from management_portal.resources.resource_refs import extract_resource_addresses
            if not extract_resource_addresses(request.message):
                settings = resident_runtime_domain.admission_settings(record)
                prepared = _prepared_input(request, record, None, False, settings=settings)
                return _queue_prepared(request, record, prepared, settings)
        input_record = copy.deepcopy(record)
    return _queue_input(request, input_record, environment, has_media)


def _accepted_relay_source(request: ResidentInput) -> tuple[str, str] | None:
    """Only the trusted, unchanged source can carry an already released ID."""
    return request.relay.source if request.relay.delegated and request.relay.sender else None


@contextmanager
def _input_commit(request: ResidentInput):
    source = request.relay.source
    with resident_prepared_input_admission.accepting(
        request.resident_id, request.message_id, request.reader,
        activation_policy=request.activation.name, relay_source=_accepted_relay_source(request),
    ) as connection:
        resident_intake_admission.before_insert(connection, request.resident_id, request.message_id)
        yield connection
        from management_portal.hatg.owner_outcomes import accepted_input
        accepted_input(connection, request.resident_id, request.message_id)
        if source:
            from .. import followup_tasks
            task = followup_tasks.stage(connection, "relay", [*source, request.resident_id, request.message_id],
                                        source=source, member_id=request.resident_id, member_message_id=request.message_id)
    if source:
        followup_tasks.wake(task)


def _execution_environment(request: ResidentInput, has_media: bool) -> dict[str, Any] | None:
    # File attachments/explicit cwd require the execution environment. Plain
    # messages need only persisted identity/configuration; resolve paths later.
    if has_media or request.working_directory or request.message.lstrip().startswith("/"):
        return resident_record_domain.find_resident(request.resident_id)
    return None


def _deliverable_record(request: ResidentInput) -> dict[str, Any]:
    """The Resident as admission reads it; the actor must be allowed to deliver to it."""

    record = resident_record_domain.find_resident_for_admission(request.resident_id)
    if not record:
        raise KeyError("resident not found")
    if not request.isolated and not request.relay.delegated and not _resident_deliverable_to_actor(record, request.actor_id):
        raise KeyError("resident not found")
    if not request.isolated:
        resident_record_domain.require_resident_registration_ready(record)
    return record


def _save_admitted_record(record: dict[str, Any]) -> None:
    if record.get("default_cwd"):
        resident_record_domain.save_resident_record(record)
    else:
        _save_admission_observations(record)


def _with_question_answer(request: ResidentInput, record: dict[str, Any]) -> ResidentInput:
    """An answer to the Resident's questions becomes the message its question set asks for."""

    from .questions import prepare_question_answer

    question_answer = prepare_question_answer(
        resident_domain_common.record_resident_id(record), request.protocol_input,
        resident_conversation_stream.get_repository(),
        facade=record if family_facade.is_facade(record) else None,
        relay_source=request.relay.source if request.relay.sender else None,
    )
    if question_answer is None:
        return request
    if not request.activation.starts_turn:
        raise ValueError("问题回答需要 enqueue_and_trigger")
    message, protocol_input = question_answer
    if request.quote:
        protocol_input = {**protocol_input, "quote": request.quote}
    return replace(request, message=message, protocol_input=protocol_input, context_refs=None)


def _receipt(request: ResidentInput, *, deferred_delivery: bool = False) -> dict[str, Any]:
    resident_id, message_id = request.resident_id, request.message_id
    resident_intake_admission.committed(resident_id, message_id)
    if request.activation.joins_active_turn:
        # Recheck under the same queue lock used by promotion. A turn may
        # finish while context is prepared; the accepted input stays queued.
        with resident_record_domain.state_lock(resident_id):
            current_record = resident_record_domain.find_resident_for_admission(resident_id)
            current = resident_execution_work.read(current_record) if current_record else {}
            inject = bool(resident_execution_work.is_active(current) and any(
                resident_input_queue_domain.queue_item_matches(item, message_id)
                for item in resident_execution_work.normalized_queue(current)
            ))
        if inject:
            return {
                **resident_input_queue_domain.inject_queued_input_into_active_turn(
                    resident_id, request.actor_id, message_id, delivered=True,
                ),
                "activation_policy": request.activation.name,
            }
    if request.relay.source is not None:
        family_facade.complete_relay(request.relay.source, request.resident_id, request.message_id)
    # A Job write projects its durable input only after every outer state
    # scope releases. Identity is available immediately, including to
    # adapters that copy this receipt; only projections wait for unlock.
    if invariant_locks.lock_held():
        deferred_result: dict[str, Any] = {
            "resident_id": request.resident_id,
            "message_id": request.message_id,
        }
        if not request.activation.starts_turn:
            deferred_result["activation_policy"] = request.activation.name
        invariant_locks.defer_until_state_unlock(
            lambda: deferred_result.update(_resolved_receipt(request, deferred_delivery))
        )
        return deferred_result
    return _resolved_receipt(request, deferred_delivery)


def _resolved_receipt(request: ResidentInput, deferred_delivery: bool) -> dict[str, Any]:
    resident_id, message_id = request.resident_id, request.message_id
    result = (resident_input_queue_domain.accepted_delivery(resident_id, message_id) if deferred_delivery else
              _resident_message_delivery_result(resident_id=resident_id, message_id=message_id))
    if not request.activation.starts_turn:
        result = dict(result)
        result["activation_policy"] = request.activation.name
        if deferred_delivery or (result.get("input_state") or {}).get("state") in {"queued", "running"}:
            result["injected"] = False
            result["delivery_status"] = "next_turn"
    return result


def _deliver_to_facade(
    request: ResidentInput, record: dict[str, Any], environment: dict[str, Any] | None,
) -> dict[str, Any]:
    """A Family facade never runs a turn: its requests wait for the
    Family Router, and an info goes to the Family's steward at once."""

    if request.activation.joins_active_turn or request.isolated:
        raise ValueError("Family 门面只接收普通消息和 info 消息")
    if request.activation.waits_as_info and not request.only_content:
        raise ValueError("info 消息只包含消息内容")
    record_id = resident_domain_common.record_resident_id(record)
    # A request may carry whatever a message to any Resident may; the
    # sender's right to each attachment and reference is checked here,
    # and the member the Router chooses reads them (decision_44cf587c1721).
    if request.input_media:
        resident_media_domain.resident_input_media(
            request.input_media, actor=request.attachment_actor, resident_id=record_id, content=request.message,
            workspace_roots=resident_runtime_domain.resident_media_workspace_roots(environment or record),
        )
    if request.context_refs:
        resolve_context_refs(request.context_refs, request.reader)
    facade_item = request.with_business_ref(request.user_message(record_id))
    facade_message = copy.deepcopy(facade_item)
    facade_message_id = str(facade_message.get("message_id") or "")
    from .. import followup_tasks
    if request.activation.waits_as_info:
        if not existing_resident_delivery(record_id, facade_item):
            from ..family.steward_notifications import family_steward_id
            with _input_commit(request) as connection:
                resident_held_infos.hold(record, facade_item)
                resident_lifecycle_domain.accept_resident_user_message(request.resident_id, facade_message)
                resident_conversation_stream.get_repository().set_input_state(record_id, facade_message_id, "completed")
                task = followup_tasks.stage(connection, "facade", [record_id, facade_message_id],
                                     resident_id=record_id, message_id=facade_message_id, actor=request.actor_id,
                                     info=True, steward_id=family_steward_id(record), family_id=(record.get("family") or {}).get("family_id", ""))
            followup_tasks.wake(task)
        return _receipt(request)
    from ..family import recovery as family_recovery

    approval = resident_prepared_input_admission.releasing_approval(facade_message_id)
    if approval is not None:
        if not approval.next_hop(record_id):
            raise ValueError("旧授权回答只绑定到了门面，请由原提问成员重新发起权限请求")
        return _deliver_projected_permission_answer(request, record, facade_item, approval=approval)

    with _input_commit(request) as connection:
        replayed = existing_resident_delivery(record_id, facade_item)
        if not replayed:
            family_chat_storage.capture(connection, record_id, facade_message["author_id"], facade_message_id,
                                        relay_source=_accepted_relay_source(request),
                                        require_speaker=not resident_domain_port.is_personal_mobile_message(record, facade_message))
            resident_lifecycle_domain.accept_resident_user_message(request.resident_id, facade_message)
            family_recovery.register(record, facade_message)
            resident_conversation_stream.get_repository().set_input_state(
                request.resident_id, facade_message_id, "queued",
            )
            resident_held_infos.release_with(record, facade_message_id)
            family_facade.show_request(record_id, facade_message_id)
            task = followup_tasks.stage(connection, "facade", [record_id, facade_message_id],
                                 resident_id=record_id, message_id=facade_message_id, actor=request.actor_id,
                                 family_id=(record.get("family") or {}).get("family_id", ""))

    if request.relay.delegated and request.relay.source is not None:
        # The inner facade has accepted the copy. Its routing effects need
        # this verified parent link before they can relay the original content.
        family_facade.complete_relay(request.relay.source, record_id, facade_message_id)

    if replayed:
        return _receipt(request, deferred_delivery=True)
    followup_tasks.wake(task)
    invariant_locks.defer_until_state_unlock(
        lambda: lineage_message_events.wake_watchers(record, facade_message_id)
    )
    # Arrival publication/routing above is reliable and retains its ordering.
    # The sender need not wait for a second aggregate/UI controls read.
    return _receipt(request, deferred_delivery=True)


def _deliver_projected_permission_answer(request: ResidentInput, record: dict, message: dict, *,
                                         approval: resident_prepared_input_admission.Approval) -> dict:
    """Admit the facade trace and the exact member answer in one transaction.

    Unlike an ordinary routed request, consent cannot wait for a Router to
    choose its recipient. Every nested facade follows the original question;
    normal relay admission still enforces membership, preferences and quota.
    """
    from ..family import recovery as family_recovery

    resident_id, message_id = request.resident_id, request.message_id
    member_id = approval.next_hop(resident_id)
    # accepting() validates the complete route at its source under all route
    # locks. Nested admissions must follow that exact route in the transaction.
    if not member_id:
        raise ValueError("原问题的提问成员已不可用，请重新加载问题")
    repository = resident_conversation_stream.get_repository()
    # The outer state lock discards deferred publication/wakes on rollback.
    # Nested admissions join this transaction, so no facade can accept an
    # approval whose permissions failed to reach the final member.
    with _input_commit(request) as connection:
        replayed = existing_resident_delivery(resident_id, message)
        if replayed and resident_id == approval.route[0]:
            if resident_prepared_input_admission.approval_for(resident_id, message) != approval:
                raise ValueError("原问题的提问成员或批准集合已变化，请重新加载问题")
        if not replayed:
            family_chat_storage.capture(connection, resident_id, message["author_id"], message_id)
            resident_lifecycle_domain.accept_resident_user_message(resident_id, message)
            family_recovery.register(record, message)
            repository.set_input_state(resident_id, message_id, "queued")
            source = _accepted_relay_source(request)
            if source is not None:
                # The next hop checks the accepted upstream link before it
                # can inherit the unchanged question answer's author.
                parent = resident_record_domain.find_resident_for_admission(source[0])
                if not family_facade.is_facade(parent):
                    raise ValueError("原问题的门面已不可用，请重新加载问题")
                family_facade.record_relay_link(parent, source[1], resident_id, message_id)
        result = resident_domain_port.relay_family_message(resident_id, message_id, member_id,
                                           request.actor_id)
        if result.get("status") != "relayed" or result.get("message_id") != message_id:
            raise ValueError("提问成员暂时不能接收授权回答，请稍后重试；尚未交出权限")
        # Persist the receipt before commit. Regular deferred relay
        # completion publishes Chat after the approval is committed.
        family_facade.record_relay_link(record, message_id, member_id, message_id)
        if not replayed:
            resident_held_infos.release_with(record, message_id)
    if not replayed:
        invariant_locks.defer_until_state_unlock(lambda: lineage_message_events.wake_watchers(record, message_id))
    return _receipt(request, deferred_delivery=True)


def _hold_info(request: ResidentInput, record: dict[str, Any]) -> dict[str, Any]:
    """An info message only waits for the next request; it never starts a turn."""

    if request.isolated:
        raise ValueError("授权调用的输入不能作为 info 消息")
    if not request.only_content:
        raise ValueError("info 消息只包含消息内容")
    record_id = resident_domain_common.record_resident_id(record)
    info_item = request.with_business_ref(request.user_message(record_id))
    if existing_resident_delivery(record_id, info_item):
        return _receipt(request)
    held_message = copy.deepcopy(info_item)
    held_message_id = str(held_message.get("message_id") or "")

    with _input_commit(request):
        resident_held_infos.hold(record, info_item)
        resident_lifecycle_domain.accept_resident_user_message(request.resident_id, held_message)
        resident_conversation_stream.get_repository().set_input_state(
            request.resident_id, held_message_id, "queued",
        )
    invariant_locks.defer_until_state_unlock(
        lambda: lineage_message_events.wake_watchers(record, held_message_id)
    )
    return _receipt(request)


def _already_in_active_turn(request: ResidentInput, record: dict[str, Any], capabilities: Any) -> bool:
    """Check that the input can join the running turn; True when a retry finds it delivered already."""

    if not capabilities.supports_active_turn_input:
        raise ValueError("该 Resident 不支持注入当前工作，请使用正常发送")
    current = resident_execution_work.read(record)
    user_item = request.with_business_ref(request.user_message(request.resident_id))
    if existing_resident_delivery(
        request.resident_id, user_item, bound_job=current, require_execution_binding=True,
    ):
        return True
    if not _injectable_turn(current):
        raise ValueError("当前 Resident 没有可注入的活动工作，请使用正常发送")
    return False


def _injectable_turn(job):
    return (resident_execution_work.is_active(job)
            and bool(resident_execution_work.submitted_execution_id(job))
            and not resident_execution_work.is_execution_held(job)
            and not resident_execution_work.completion_applied(job)
            and not job.get("stop_requested_at")
            and job.get("execution_terminal_status") not in TERMINAL_STATUSES
            and not resident_execution_work.is_compact(job))


def _require_supported_input(request: ResidentInput, capabilities: Any) -> None:
    input_media = request.input_media
    if input_media is not None and not isinstance(input_media, (list, tuple)):
        raise ValueError("input_media must be an array")
    for media in input_media or ():
        media_type = str(
            (media.get("type") or media.get("media_type") or media.get("kind") or "image")
            if isinstance(media, dict) else "image"
        ).strip().casefold()
        if media_type == "file" and not capabilities.local_tools:
            raise ValueError("该 Resident ExecutionProvider 不读取本地文件附件")
        if media_type != "file" and not resident_execution_provider.accepts_images(capabilities):
            raise ValueError("该 Resident ExecutionProvider 不读取图片输入")


def _queue_input(
    request: ResidentInput, input_record: dict[str, Any], environment: dict[str, Any] | None, has_media: bool,
) -> dict[str, Any]:
    """Resolve the input outside the state lock, then answer it as a command or queue it as work."""


    prepared = _prepared_input(request, input_record, environment, has_media)
    resident_domain_port.recheck_quota_closed_intake(input_record)
    resident_id, message_id = request.resident_id, request.message_id
    with resident_intake_admission.scope(resident_id, message_id), resident_record_domain.state_lock(resident_id, transactional=False):
        record = _deliverable_record(request)
        if prepared.environment is not None:
            # Keep current admission facts, adding only the prepared filesystem view.
            for field in ("default_cwd", "workspace_path", "workspace_root", "workspace_bindings", "workspace_paths", "owned_workspace"):
                if field in prepared.environment:
                    record[field] = prepared.environment[field]
        return _queue_prepared(request, record, prepared, resident_runtime_domain.admission_settings(record))


def _queue_prepared(request, record, prepared, settings):
    if not prepared.deferred_delivery:
        answered = _answer_command(request, record, settings, prepared)
        if answered is not None:
            return answered
    inject, merge = _automatic_queue_policy(request, prepared, settings)
    running, append_only = _work_ahead(record, request.message_id if prepared.deferred_delivery and not (inject or merge) else "")
    if not running and not resident_backend.record_session_id(record):
        return _bootstrap_session(request, record, prepared)
    try:
        return _enqueue(request, record, prepared, settings, running, append_only, inject=inject, merge=merge)
    except resident_execution_work.ExistingTraceInput:
        # A trace or group can outlive its local receipt. The tentative
        # transaction rolled back. Resolve ancestry and replay under the lock.
        running, _ = _work_ahead(record, "")
        return _enqueue(request, record, prepared, settings, running, False, inject=inject, merge=merge)


def _prepared_input(
    request: ResidentInput, record: dict[str, Any], environment: dict[str, Any] | None, has_media: bool,
    *, settings=None,
) -> _PreparedInput:
    message = request.message
    cwd = _resident_message_cwd(environment, request.working_directory) if environment is not None else None
    _ensure_backend_accepts_context_refs(record, request.context_refs)
    from management_portal.execution.prompt import prompt_injection
    if settings is None:
        settings = resident_runtime_domain.admission_settings(record)
    choices = prompt_injection.resolve(settings.get("prompt_injection"))
    context_refs = resolve_context_refs(
        request.context_refs, request.attachment_actor,
        message if choices["message_envelope"] == "every_turn" else "",
    )
    media_roots = resident_runtime_domain.resident_media_workspace_roots(environment) if has_media else ()
    facade_record = (resident_record_domain.find_resident(request.relay.source[0])
                     if request.relay.sender and request.input_media else None)
    if facade_record:
        # The facade accepted attached paths within its own Workspaces.
        media_roots = (*media_roots, *resident_runtime_domain.resident_media_workspace_roots(facade_record))
    attachments = resident_media_domain.resident_input_media(
        request.input_media,
        actor=request.attachment_actor,
        resident_id=resident_domain_common.record_resident_id(record),
        content=message,
        workspace_roots=media_roots,
    )
    if attachments:
        environment = environment or resident_record_domain.find_resident(request.resident_id)
        attachments = resident_media_domain.stage_resident_input_images(
            attachments, resident_record_domain.sessions_path(environment or record), request.message_id,
        )
    input_media = [item for item in attachments if item["media_type"] == "image"]
    file_references = {
        item.get("reference_source", item["source"]): item["source"]
        for item in attachments if item["media_type"] == "file"
    }
    authored_parts = (request.protocol_input or {}).get("content_parts")
    provider_input = message_quotes.with_quote(
        (resident_message_contract.inline_message_text(authored_parts, file_references) or message)
        if authored_parts else message,
        request.quote,
    )
    goal_command = slash_commands.parse_goal_command(message)
    last_user_message = last_user_message_text(request.resident_id) if goal_command.get("action") == "get" else ""
    return _PreparedInput(
        deferred_delivery=not message.lstrip().startswith("/"),
        environment=environment,
        cwd=cwd,
        context_refs=context_refs,
        input_media=input_media,
        provider_input=provider_input,
        file_references=file_references,
        goal_command=goal_command,
        last_user_message=last_user_message,
    )


def _answer_command(
    request: ResidentInput, record: dict[str, Any], runtime_settings: dict[str, Any], prepared: _PreparedInput,
) -> dict[str, Any] | None:
    """Answer the slash command the input is; None when the input is work for a turn."""

    scope_label = "Resident Session"
    result: dict[str, Any] = {}
    goal_payload = (
        resident_record_domain.resident_goal_payload(
            record,
            job=resident_execution_work.read(record),
            last_user_message=prepared.last_user_message,
        )
        if prepared.goal_command.get("action") == "get"
        else {}
    )
    # Every agent Provider answers the slash commands it declares, with or without a session.
    if request.runs_commands and resident_backend.execution_backend(record) in AGENT_PROVIDERS:
        result = resident_session_backend_domain.handle_resident_native_command(
            record,
            request.message,
            runtime_settings,
            session_id=resident_backend.record_session_id(record),
            cwd=str(prepared.cwd),
            actor=request.actor_id,
            can_update_runtime=True,
            can_manage_permissions=True,
            scope_label=scope_label,
            updated_at=resident_domain_common.now_iso(),
            token_usage=resident_record_domain.session_token_usage_payload(record),
            goal=goal_payload,
        )
    if result.get("native_compact"):
        return _queue_compaction_command(request, record, prepared)
    if request.runs_commands and not result.get("handled") and not result.get("native_goal"):
        result = slash_commands.handle_slash_command(
            request.message,
            runtime_settings,
            scope_label=scope_label,
            token_usage=resident_record_domain.session_token_usage_payload(record),
            backend=resident_backend.execution_backend(record),
        )
    if result.get("handled"):
        return _answer_portal_command(request, record, result, prepared)
    return None


def _queue_compaction_command(
    request: ResidentInput, record: dict[str, Any], prepared: _PreparedInput,
) -> dict[str, Any]:
    record_id = resident_domain_common.record_resident_id(record)
    command_message = request.user_message(record_id)
    if not existing_resident_delivery(
        record_id,
        command_message,
        bound_job=resident_execution_work.read(record),
        require_execution_binding=True,
    ):
        _queue_resident_compaction(record, request, user_message=command_message)
    return _receipt(request, deferred_delivery=prepared.deferred_delivery)


def _answer_portal_command(
    request: ResidentInput, record: dict[str, Any], result: dict[str, Any], prepared: _PreparedInput,
) -> dict[str, Any]:
    record_id = resident_domain_common.record_resident_id(record)
    command_message = request.user_message(record_id)
    if existing_resident_delivery(record_id, command_message):
        return _receipt(request, deferred_delivery=prepared.deferred_delivery)
    if result.get("updates"):
        resident_runtime_domain.write_resident_runtime_settings(record, result["updates"])
    command_payload = result.get("command_payload")
    if (
        isinstance(command_payload, dict)
        and command_payload.get("type") == "codex_runtime_control"
        and command_payload.get("command") == "fast"
    ):
        result["active_turn_settings_update"] = resident_input_queue_domain.submit_active_turn_settings(
            record,
            request.actor_id,
            control_key=f"slash-fast:{request.message_id}",
            service_tier=str(command_payload.get("service_tier") or ""),
            source="slash_fast",
        )
    with _input_commit(request):
        _persist_synchronous_command_exchange(
            record_id,
            request.actor_id,
            request.message,
            request.message_id,
            result,
            user_message=command_message,
        )
    record["updated_at"] = resident_domain_common.now_iso()
    _save_admitted_record(record)
    return _receipt(request, deferred_delivery=prepared.deferred_delivery)


def _work_ahead(record: dict[str, Any], message_id: str) -> tuple[dict[str, Any], bool]:
    """Return the preceding work and whether only its identity is needed for a fresh tail append."""

    from . import initialization as resident_initialization
    from ..state_store import get_lineage_data_store

    initialization_blocked = resident_initialization.blocked(record)
    if message_id and not initialization_blocked:
        target = get_lineage_data_store().executions.queue_target(record["resident_id"], message_id)
        if target:
            return target, True
    running = resident_execution_work.read(record)
    if not initialization_blocked and not resident_execution_work.is_active(running):
        running = {"queue": running["queue"]} if running.get("queue") else {}
    if initialization_blocked:
        running['queue'] = resident_initialization.waiting_inputs(record, running)
        if not running.get('operation'):
            running = {'queue': running['queue'], 'operation': 'context_fork_create',
                       'outcome': 'failed', 'error': str(record.get('last_error') or '等待初始化恢复')}
    return running, False


def _bootstrap_session(request: ResidentInput, record: dict[str, Any], prepared: _PreparedInput) -> dict[str, Any]:
    """The first input of a Resident without a session runs as the turn that creates it."""

    queue_bootstrap_resident_session(
        record,
        message=prepared.provider_input,
        actor_id=request.actor_id,
        message_id=request.message_id,
        context_refs=prepared.context_refs,
        input_media=prepared.input_media,
        working_directory=prepared.cwd,
        runtime_context=request.runtime_context,
        activation_policy=request.activation.name,
        business_ref=request.business_ref,
        lineage_id=request.lineage_id,
        delivery_message_id=request.message_id if prepared.deferred_delivery else "",
        user_message=request.user_message(resident_domain_common.record_resident_id(record), prepared.file_references),
        intake_request=request,
    )
    record["session_state"] = resident_record_domain.record_backend_session_state(record)
    record["last_error"] = ""
    record["updated_at"] = resident_domain_common.now_iso()
    _save_admitted_record(record)
    return _receipt(request, deferred_delivery=prepared.deferred_delivery)


def _automatic_queue_policy(request, prepared, settings) -> tuple[bool, bool]:
    """Choose injection and waiting-queue merge at the receiving Resident."""
    from management_common.async_questions import answered_set

    if not prepared.deferred_delivery or not request.activation.starts_turn or request.isolated:
        return False, False
    # The active turn may be waiting for this answer. Keep its own delivery
    # identity even when the provider cannot append and it must start a turn.
    if answered_set(request.protocol_input) or any(
        part.get("type") == "question_answer_revision" and part.get("source_message_id")
        and part["source_message_id"] == (request.quote or {}).get("message_id")
        for part in (request.protocol_input or {}).get("content_parts") or []
    ):
        return True, False
    return bool(settings.get("auto_inject")), bool(settings.get("auto_merge"))


def _can_auto_inject(record, job):
    if not _injectable_turn(job):
        return False
    if not resident_execution_provider.provider_for(record).capabilities.supports_active_turn_input:
        return False
    head = job.get("user_message_id")
    return not head or not resident_input_scope.contains_any(record["resident_id"], [head])


def _enqueue(
    request: ResidentInput,
    record: dict[str, Any],
    prepared: _PreparedInput,
    runtime_settings: dict[str, Any],
    running: dict[str, Any],
    append_only: bool,
    *,
    inject: bool,
    merge: bool,
) -> dict[str, Any]:
    """Queue the input behind the Job that runs, or start a Job with it."""

    now = resident_domain_common.now_iso()
    intake_state = resident_record_domain.resident_intake_state(record)
    user_item = request.with_business_ref(request.user_message(
        request.resident_id, prepared.file_references, fresh=True,
    ))
    if not append_only and existing_resident_delivery(
        resident_domain_common.record_resident_id(record),
        user_item,
        bound_job=running,
        restore_signature=True,
        require_execution_binding=True,
    ):
        return _receipt(request, deferred_delivery=prepared.deferred_delivery)
    queue_item = _queue_item(request, record, prepared, runtime_settings, user_item, now)
    starts_job = not running and intake_state == resident_state.INTAKE_OPEN
    if not prepared.deferred_delivery:
        invariant_locks.defer_until_state_unlock(
            lambda: lineage_message_events.wake_watchers(record, str(user_item.get("message_id") or ""))
        )
    job = running
    merge_waiting = False
    if starts_job:
        job = {
            **queue_item,
            "execution_id": f"execution-{secrets.token_hex(12)}",
            "started_at": now,
            "updated_at": now,
            "error": "",
            "queue": [],
        }
        job[resident_state.INTAKE_FIELD] = intake_state
    elif not append_only:
        job[resident_state.INTAKE_FIELD] = intake_state
        if (inject and intake_state == resident_state.INTAKE_OPEN
                and _can_auto_inject(record, job)):
            resident_input_queue_domain.stage_injection(job, queue_item, request.actor_id)
        else:
            job["queue"] = [*resident_execution_work.normalized_queue(job), queue_item]
            merge_waiting = merge and len(job["queue"]) > 1
        job["updated_at"] = now
    with _input_commit(request) as connection:
        if merge_waiting:
            from . import mailbox
            mailbox.merge_waiting(request.resident_id, job["queue"], now)
        if prepared.deferred_delivery:
            resident_execution_work.admit(connection, record, job, user_item, waiting=queue_item if append_only else None)
        else:
            record_message = _user_message_recorder(request.activation, starts_now=starts_job)
            record_message(request.resident_id, user_item)
            resident_execution_work.write(record, job)
    if append_only:
        # The current session did not change. The queue transaction already
        # updated Resident activity, and the next turn owns prompt settings.
        return _receipt(request, deferred_delivery=True)
    if starts_job:
        record["session_state"] = "running"
    elif not resident_execution_work.is_active(job):
        record["session_state"] = "queued"
    record["updated_at"] = now
    _save_admitted_record(record)
    return _receipt(request, deferred_delivery=prepared.deferred_delivery)


def _queue_item(
    request: ResidentInput,
    record: dict[str, Any],
    prepared: _PreparedInput,
    runtime_settings: dict[str, Any],
    user_item: dict[str, Any],
    now: str,
) -> dict[str, Any]:
    provider_message = resident_media_domain.provider_message_with_native_media(
        record,
        prepared.provider_input,
        prepared.input_media,
    )
    queue_item = resident_execution_work.new_item(
        user_item,
        request.message,
        provider_message,
        now,
        prepared.context_refs,
        prompt_cwd=str(prepared.cwd) if prepared.cwd is not None else "",
        input_media=prepared.input_media,
    )
    queue_item.update(
        message=provider_message,
        actor=request.actor_id,
        runtime_context=request.runtime_context,
        additional_skills=request.additional_skills,
        activation_policy=request.activation.name,
    )
    queue_item.update(resident_runtime_domain.resident_session_prompt_controls(runtime_settings))
    if request.lineage_id:
        queue_item["lineage_id"] = str(request.lineage_id).strip()
    return request.with_business_ref(queue_item)


def _user_message_recorder(
    activation: ActivationPolicy, *, starts_now: bool,
) -> Callable[[str, Mapping[str, Any]], Any]:
    """An input that starts its turn now enters the Conversation at once; any other waits in the Mailbox."""

    if starts_now and activation.starts_turn:
        return resident_lifecycle_domain.persist_resident_user_message
    return resident_lifecycle_domain.accept_resident_user_message


def require_no_pending_lifecycle(resident_id: str) -> None:
    """Folder writes wait until a pending move has relocated the Resident folder."""

    if resident_record_domain.lifecycle_operations().pending(resident_id):
        raise ValueError("Resident 生命周期操作正在完成，请稍后编辑")


def last_user_message_text(resident_id: str) -> str:
    message = resident_conversation_stream.get_repository().latest_message(
        resident_id,
        role="user",
    )
    return resident_domain_common.protocol_message_text(message) if isinstance(message, dict) else ""


def resolve_context_refs(
    selection: object,
    actor: str = "",
    content: object = "",
) -> dict[str, Any]:
    return agent_context_selection.resolve(
        selection,
        actor=actor,
        content=content,
    )


def queue_bootstrap_resident_session(
    record: dict[str, Any],
    *,
    message: str,
    actor_id: str,
    context_refs: object = None,
    input_media: object = None,
    working_directory: Path | None = None,
    operation: str = "",
    append_user_message: bool = True,
    runtime_context: str = "",
    message_id: str = "",
    user_message: Mapping[str, Any] | None = None,
    activation_policy: str = "enqueue_and_trigger",
    business_ref: str = "",
    lineage_id: str = "",
    delivery_message_id: str = "",
    intake_request: ResidentInput | None = None,
) -> dict[str, Any]:
    message = str(message or "")
    if not message.strip():
        raise ValueError("message required")

    now = resident_domain_common.now_iso()
    resolved_refs = context_refs if isinstance(context_refs, dict) else {}
    resolved_input_media = (
        list(input_media) if isinstance(input_media, list) else []
    )
    provider_message = resident_media_domain.provider_message_with_native_media(
        record,
        message,
        resolved_input_media,
    )
    user_message_id = str(message_id or "").strip()
    user_item: dict[str, Any] = {}
    if append_user_message:
        user_item = (
            dict(user_message)
            if isinstance(user_message, Mapping)
            else resident_input_queue_domain.build_message(
                "user", message, actor_id, message_id=message_id,
            )
        )
        if business_ref:
            user_item["business_ref"] = str(business_ref).strip()[:500]
        if existing_resident_delivery(
            resident_domain_common.record_resident_id(record),
            user_item,
            bound_job=resident_execution_work.read(record),
            require_execution_binding=True,
        ):
            return resident_execution_work.read(record)
        user_message_id = str(user_item.get("message_id") or "")
    job = {
        "user_message_id": user_message_id,
        "raw_message": message,
        "message": provider_message,
        "effective_message": provider_message,
        "actor": actor_id,
        "context_refs": resolved_refs,
        "input_media": resolved_input_media,
        "runtime_context": resident_prompt_domain.normalized_runtime_context(runtime_context),
        "started_at": now,
        "updated_at": now,
        "error": "",
        "queue": [],
        "bootstrap_session": True,
        "activation_policy": activation_policy,
    }
    if business_ref:
        job["business_ref"] = str(business_ref).strip()[:500]
    if lineage_id:
        job["lineage_id"] = str(lineage_id).strip()
    if operation:
        job["operation"] = operation
    if working_directory is not None:
        job["prompt_cwd"] = str(working_directory)
        job["working_directory"] = str(working_directory)
    job[resident_state.INTAKE_FIELD] = resident_record_domain.resident_intake_state(record)
    if user_item:
        job["input_message"] = copy.deepcopy(user_item)
        record_message = _user_message_recorder(
            ACTIVATION_POLICIES[activation_policy],
            starts_now=resident_record_domain.resident_intake_state(record) == resident_state.INTAKE_OPEN,
        )
    if user_item and record.get("intake_open") is False:
        from .execution_storage import queue_input
        job = {"queue": [queue_input(job)], "intake_state": "closed"}
    else:
        resident_execution_work.ensure_execution_id(job)
    if not user_item:
        resident_execution_work.write(record, job)
        return job
    commit = (_input_commit(intake_request) if intake_request is not None else
              resident_prepared_input_admission.accepting(resident_domain_common.record_resident_id(record),
                  user_message_id, actor_id, activation_policy=activation_policy))
    with commit as connection:
        if delivery_message_id:
            resident_execution_work.admit(connection, record, job, user_item)
        else:
            record_message(resident_domain_common.record_resident_id(record), user_item)
            resident_execution_work.write(record, job)
    return job


@resident_lineage.access_snapshot_scope()
def deliver_resident_message_content(
    resident_id: str,
    actor: str,
    content: str,
    context_refs: object = None,
    working_directory: str = "",
    input_media: object = None,
    **options: Any,
) -> dict[str, Any]:
    """Send to one exact Resident; genealogy never participates in routing."""

    result = persist_resident_input(
        # Existence, registration and delivery permissions are checked by
        # _deliverable_record after relay validation, not by a duplicate read.
        str(resident_id or "").strip(),
        actor,
        content,
        context_refs,
        working_directory,
        input_media=input_media,
        **options,
    )
    return dict(result)
