"""Prove the authenticated input a Resident is currently acting on.

Society checks the calling Resident's permission-request switch, active running
input ownership, and direct authenticated sender (User or Resident, including
persisted Family relay chains); the permission owner checks issuer rights and
signs/audits in this transaction.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from management_common.location_records import located_record
from management_portal.execution import transaction_facts
from management_common.principal.principal_core import MAILBOX_SENDER, actor_principal, validate_message_origin
from management_portal import permission_system
from management_portal.permission_system import inline

from . import (
    conversation_stream as resident_conversation_stream,
    execution_storage as resident_execution_storage,
    execution_work as resident_execution_work,
    record_domain as resident_record_domain,
)
from ..family.relay_marks import parse_relay_mark
from ..family.relay_reference import MAX_RELAY_HOPS
from ..lineage.data_mailbox import lock_active_resident
from ..state_store import get_lineage_data_store


def _refuse(reason: str):
    raise PermissionError("Permission request requires " + reason)


def text_parts_digest(message: Mapping) -> str:
    """Hash direct text parts with exact part boundaries and Unicode codepoints."""
    texts = [
        part["text"]
        for part in message.get("content_parts") or []
        if isinstance(part, Mapping) and part.get("type") == "text" and isinstance(part.get("text"), str)
    ]
    return hashlib.sha256(json.dumps(
        texts, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _source(item: Mapping, message_id: str) -> Mapping | None:
    if item.get("user_message_id") == message_id:
        return item
    for member in item.get("mailbox_members") or []:
        found = _source(member, message_id)
        if found is not None:
            return found
    return None


def _source_proof(message: Mapping, message_id: str, *, actor: str = "") -> tuple[str, str]:
    if message.get("message_id") != message_id or message.get("role") != "user":
        _refuse("the original accepted input message")
    try:
        origin = validate_message_origin(message.get("origin") or {})
    except (ValueError, TypeError):
        _refuse("an authenticated source origin")
    sender = origin["sender"]
    if (
        sender["kind"] not in {"user", "resident"}
        or message.get("author_id") != sender["id"]
        or (actor and actor != sender["id"])
        or origin.get("initiated_by", sender) != sender
    ):
        _refuse("a direct authenticated User or Resident sender, not a forwarded identity")
    return sender["id"], text_parts_digest(message)


def _original(repository, resident_id: str, message_id: str) -> Mapping:
    """Read the first accepted segment, never an inherited/harness display copy."""
    from management_portal.execution.agent_data.data_chat import chat_payload
    from management_portal.execution.agent_data_contract import chat_segment_id

    try:
        segment = repository.agent_data.segment(chat_segment_id(resident_id, message_id))
    except KeyError:
        _refuse("the original accepted message segment")
    if segment.get("created_by_agent_id") != resident_id:
        _refuse("the source conversation's own accepted message")
    return chat_payload(segment["segment_id"], segment["metadata"], segment["content"])


def _delivered_inputs(connection, repository, caller: str, execution_id: str, job: Mapping):
    """Original messages actually admitted to this execution, not queued controls."""
    bound = job["user_message_id"]
    rows = transaction_facts.admitted_inputs(connection, execution_id)
    for row in rows:
        mid = row["message_id"]
        item = _source(job, mid)
        if row["role"] in {"primary", "member"} and item is not None:
            yield mid, item.get("input_message") or {}, str(item.get("actor") or "")
        elif row["role"] == "info":
            shown = repository.message(caller, mid) or {}
            state = connection.execute(
                "SELECT state FROM conversation_input_states WHERE resident_id=%s AND message_id=%s",
                (caller, mid),
            ).fetchone()
            if shown.get("released_with") == bound and state and state["state"] == "completed":
                yield mid, _original(repository, caller, mid), ""
    # The execution owner persists provider_input.append relations only after
    # confirmed Provider delivery. Pending controls have no such relation.
    rows = transaction_facts.appended_input_sources(connection, caller, execution_id)
    for row in rows:
        mid = (located_record(row["metadata_json"]).get("message") or {}).get("message_id")
        if mid:
            yield mid, _original(repository, caller, mid), ""


def _resolve_source(connection, repository, caller: str, execution_id: str, job: Mapping, message_id: str):
    """Resolve a delivered input or accepted relay alias to its original source."""
    for delivered_id, message, actor in _delivered_inputs(connection, repository, caller, execution_id, job):
        holder, held_id = caller, delivered_id
        visited = {(holder, held_id)}
        matched = held_id == message_id
        for hops in range(MAX_RELAY_HOPS + 1):
            # A business_ref alone is not authority. Validate the accepted
            # reverse link and retain its row through permission commit.
            source = parse_relay_mark(repository.message_business_ref(holder, held_id))
            if source is None:
                if matched:
                    if hops:
                        message, actor = _original(repository, holder, held_id), ""
                    return holder, held_id, message, actor
                break
            if source in visited or hops == MAX_RELAY_HOPS:
                break
            source_resident, source_id = source
            ledger = connection.execute(
                "SELECT value FROM family_relay_entries WHERE resident_id=%s AND section='links' "
                "AND message_id=%s AND expires_at>now() FOR SHARE", (source_resident, source_id),
            ).fetchone()
            link = located_record(ledger["value"]) if ledger else None
            if not link or (link.get("resident_id"), link.get("message_id")) != (holder, held_id):
                break
            visited.add(source)
            holder, held_id = source
            matched = matched or held_id == message_id
    _refuse("a delivered input or its persisted accepted Family relay source")


def verified_relay_user(caller: str, execution_id: str, job: Mapping, message: Mapping) -> str:
    """Authenticate the human behind the running primary Family copy, without issuing a grant."""
    bound = job.get("user_message_id")
    if not bound or message.get("message_id") != bound or message.get("role") != "user":
        return ""
    sender = message["origin"]["sender"]
    if sender["kind"] != "user" or sender["id"] != message.get("author_id"):
        return ""
    store = get_lineage_data_store()
    try:
        with store.database.transaction() as connection:
            # ResourceService does not host ExecutionService. Keep relay references,
            # original segments and cancellation checks on the same transaction.
            repository = resident_conversation_stream.ResidentConversationRepository(
                store, transaction_facts.InputFacts(connection),
            )
            source, mid, original, actor = _resolve_source(
                connection, repository, caller, execution_id, job, bound,
            )
            if (source, mid) == (caller, bound) or original.get("content_parts") != message.get("content_parts"):
                return ""
            issuer, _ = _source_proof(original, mid, actor=actor)
            state = connection.execute(
                "SELECT state FROM conversation_input_states WHERE resident_id=%s AND message_id=%s",
                (source, mid),
            ).fetchone()
            if issuer != sender["id"] or not state or state["state"] == "cancelled":
                return ""
            return issuer
    except (PermissionError, KeyError, ValueError):
        return ""


def _resolve_sender(connection, repository, caller: str, execution_id: str, job: Mapping, message_id: str | None):
    bound = job["user_message_id"]
    if message_id is not None:
        source_resident, source_id, source_message, source_actor = _resolve_source(
            connection, repository, caller, execution_id, job, message_id,
        )
        issuer, source_digest = _source_proof(source_message, source_id, actor=source_actor)
        return source_resident, source_id, issuer, source_digest

    source_resident, source_id, source_message, source_actor = _resolve_source(
        connection, repository, caller, execution_id, job, bound,
    )
    origin = source_message.get("origin")
    if isinstance(origin, Mapping) and origin.get("sender") == MAILBOX_SENDER and job.get("mailbox_members"):
        resolved = []
        for member in job.get("mailbox_members") or []:
            member_id = str(member.get("user_message_id") or "").strip()
            if not member_id:
                _refuse("a single unambiguous sender; pass message_id for the specific Mailbox member")
            m_resident, m_id, m_message, m_actor = _resolve_source(
                connection, repository, caller, execution_id, job, member_id,
            )
            m_issuer, m_digest = _source_proof(m_message, m_id, actor=m_actor)
            resolved.append((m_resident, m_id, m_issuer, m_digest))
        if len({entry[2] for entry in resolved}) != 1:
            _refuse("a single unambiguous sender; pass message_id for the specific Mailbox member")
        return resolved[0]
    issuer, source_digest = _source_proof(source_message, source_id, actor=source_actor)
    return source_resident, source_id, issuer, source_digest


def request_permission(
    *,
    caller: str,
    execution_id: str,
    credentials: list[dict[str, str]],
    message_id: str | None = None,
    expires_in_seconds: int | None = None,
) -> dict:
    """Request sender-held credentials for this authenticated Resident's current input."""
    if actor_principal(caller).kind != "resident":
        _refuse("an authenticated Resident caller")
    if message_id is not None and (not isinstance(message_id, str) or not message_id.strip()):
        raise ValueError("message_id must be a nonempty string when provided")
    if not isinstance(credentials, list) or not 1 <= len(credentials) <= 20:
        raise ValueError("credentials requires 1..20 exact permissions")
    if any(
        not isinstance(item, dict)
        or set(item) != {"a", "resource_id"}
        or any(not isinstance(item[key], str) or not item[key].strip() for key in ("a", "resource_id"))
        for item in credentials
    ):
        raise ValueError("each credential contains only nonempty a and resource_id")
    if not execution_id:
        _refuse("the calling execution association")
    store = get_lineage_data_store()
    repository = resident_conversation_stream.get_repository()
    # Resident mutation lock has the same ordering as stop/admission/settings.
    # Pin its config and work rows too, so settings or cancellation cannot race commit.
    with resident_record_domain.state_lock(caller, transactional=True), store.database.transaction() as connection:
        try:
            lock_active_resident(connection, caller)
        except KeyError:
            _refuse("a live Resident identity")
        config = connection.execute(
            "SELECT execution_settings_json FROM residents WHERE resident_id=%s FOR SHARE",
            (caller,),
        ).fetchone()
        settings = located_record(config["execution_settings_json"]) if config else {}
        if settings.get("allow_request_permission", True) is not True:
            raise PermissionError(
                "当前 Resident 未开启「自动申请发送方权限」开关，不能直接申请发送方权限；"
                "请使用带 credentials 的 portal-question 卡片请持有者确认"
            )
        row = connection.execute(
            "SELECT execution_id,input_message_id,event_cursor,progress_json,"
            "preparation_json->'input_message' AS input_message,"
            "preparation_json->'mailbox_members' AS mailbox_members "
            "FROM resident_execution_work WHERE resident_id=%s FOR SHARE", (caller,),
        ).fetchone()
        if row is None:
            _refuse("a current business execution")
        job = resident_execution_storage.unpack(row, content=False)
        job["input_message"] = row["input_message"]
        job["mailbox_members"] = row["mailbox_members"] or []
        bound = job.get("user_message_id")
        if not bound:
            _refuse("a business input lifetime anchor")
        inline.lock(connection, bound)
        # These facts are read after the exact same lifetime lock as terminal
        # credential cleanup. A terminal writer may finish before us, or clean
        # our committed grant afterwards; it cannot leave a surviving grant.
        state = connection.execute(
            "SELECT state FROM conversation_input_states WHERE resident_id=%s AND message_id=%s",
            (caller, bound),
        ).fetchone()
        if (
            not state
            or state["state"] != "running"
            or job.get("execution_id") != execution_id
            or not resident_execution_work.is_active(job)
            or not job.get("submitted_at")
            or job.get("operation")
            or job.get("stop_requested_at")
            or job.get("execution_terminal_status")
        ):
            _refuse("the actively executing input, not queued, stopped or historical work")
        execution = transaction_facts.lock_execution_status(connection, execution_id)
        if not execution or execution["agent_id"] != caller or execution["status"] != "running":
            _refuse("this Resident's running execution")
        source_resident, source_id, issuer, source_digest = _resolve_sender(
            connection, repository, caller, execution_id, job,
            message_id.strip() if isinstance(message_id, str) else None,
        )
        if actor_principal(issuer).kind == "resident":
            try:
                lock_active_resident(connection, issuer)
            except KeyError:
                _refuse("an active Resident sender")
        return permission_system.request_permission(
            connection,
            issuer=issuer,
            resident_id=caller,
            message_id=source_id,
            bound_input_message_id=bound,
            execution_id=execution_id,
            source_resident_id=source_resident,
            credentials=credentials,
            source_digest=source_digest,
            expires_in_seconds=expires_in_seconds,
        )
