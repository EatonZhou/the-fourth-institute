"""The questions waiting for a User's answer, across every Resident Conversation.

An Agent message asks a User something in two ways: a question set (its
``portal-question`` fences, answered with one message) or a native tool
request (``request_user_input``, ``request_approval``, ``mcp_elicitation``),
answered while its turn waits. The Conversation stores recipients by answer slot
in the transaction recording the asking message, so a
read does not depend on how far back the message lies in its Conversation.

Who is asked: each User the message names as recipient, and the User who
wrote the input the message answers (every member of a Mailbox group).  An
input a Resident wrote asks no User, and nothing is inferred from question
marks or from who may manage the Resident.  A relayed input keeps its
sender; the User then answers in the outermost Family facade that holds the
relay, so the row opens there while its key stays the member's message.

The recipient index is committed with each Conversation event. A durable repair
task preserves message delivery when attribution is temporarily unavailable.
Reads check the current question, Family relay and caller permissions.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
import time
from collections.abc import Mapping
from typing import Any

from management_common.actor_identity import canonical_actor_id
from management_common.async_questions import decode_question_content, question_set
from management_common.principal.principal_core import Principal, actor_principal, message_attribution, message_recipients
from management_common.provider.interactions import INTERACTIVE_TOOL_NAMES


LOGGER = logging.getLogger(__name__)

from . import user_pending_question_storage as storage
from . import background_tasks as tasks


class PendingRepair(RuntimeError):
    """Some questions still need their recipient attribution repaired."""


def _user_key(user_id: object) -> str:
    return canonical_actor_id(user_id).casefold()


def request_key(source_resident_id: str, source_message_id: str) -> str:
    return f"{source_resident_id}/message/{source_message_id}"


def _native_kind(part: Mapping[str, Any]) -> str:
    return "approval" if part.get("tool_name") == "request_approval" else "question"


def asked_kind(resident_id: str, message: Mapping[str, Any]) -> str:
    """What an Agent message asks: a native request kind, ``question_set``, or "" for nothing."""

    if message.get("role") != "agent":
        return ""
    parts = [dict(part) for part in message.get("content_parts") or [] if isinstance(part, Mapping)]
    for part in parts:
        if part.get("type") == "tool_call" and part.get("tool_name") in INTERACTIVE_TOOL_NAMES:
            return _native_kind(part)
    decoded = {**message, "content_parts": decode_question_content(parts, resident_id, str(message.get("message_id") or ""))}
    return "question_set" if question_set(decoded) is not None else ""


def _answered_inputs(resident_id: str, message: Mapping[str, Any]) -> list[str]:
    from .resident import mailbox as resident_mailbox

    reply_to = str(message.get("reply_to_message_id") or "").strip()
    if not reply_to:
        return []
    return resident_mailbox.members_of({"resident_id": resident_id}, reply_to) or [reply_to]


def _open_place(resident_id: str, input_id: str, message_id: str, author: str, repository: Any) -> str:
    """Where the input's author sees the question: the outermost facade holding the relay they wrote.

    A marked relay is followed edge by edge; an unmarked (historical) one is
    asked of each Family facade around the Resident, as its projection does.
    """

    from .family import facade as family_facade; from .resident import record_domain as resident_record_domain

    place = resident_id
    sources = family_facade.relay_sources_of(resident_id, input_id)
    for facade_id, facade_message_id in sources:
        relayed = repository.message(facade_id, facade_message_id) or {}
        if _user_key(relayed.get("author_id")) == author:
            place = facade_id
    if sources:
        return place
    for facade_id in family_facade.identities_of(resident_id)[1:]:
        facade = resident_record_domain.find_resident(facade_id)
        found = family_facade.relayed_reply(facade, message_id) if family_facade.is_facade(facade) else None
        if found is None or found["worker_id"] != resident_id:
            continue
        relayed = repository.message(facade_id, found["request_message_id"]) or {}
        if _user_key(relayed.get("author_id")) == author:
            place = facade_id
    return place


def _input_user(message: Mapping[str, Any]) -> str:
    if message.get("role") != "user":
        return ""
    author = message.get("author_id")
    if not isinstance(author, str) or not author.strip():
        return ""
    try:
        origin = message_attribution(message).get("origin")
        if origin is None:
            principal = actor_principal(author)
        else:
            sender = origin["sender"]
            principal = Principal.from_dict(origin["initiated_by"] if sender["kind"] == "mailbox" else sender)
        return principal.id if principal.kind == "user" and principal.id.casefold() != "system" else ""
    except (TypeError, ValueError):
        return ""


def asked_users(resident_id: str, message: Mapping[str, Any], repository: Any) -> dict[str, str]:
    """``{user: resident to open}`` for each User an Agent message asks."""

    asked: dict[str, str] = {}
    for recipient in message_recipients(message):
        if recipient.get("kind") == "user" and recipient.get("id"):
            asked.setdefault(_user_key(recipient["id"]), resident_id)
    message_id = str(message.get("message_id") or "")
    for input_id in _answered_inputs(resident_id, message):
        stored = repository.message(resident_id, input_id) or {}
        author = _input_user(stored)
        if not author:
            continue
        key = _user_key(author)
        asked.setdefault(key, _open_place(resident_id, input_id, message_id, key, repository))
    return asked


def rows_for(resident_id: str, message: Mapping[str, Any], repository: Any, *, recipients=None) -> list[storage.Recipient]:
    """The index rows of one message; raises when they cannot be worked out."""

    kind = asked_kind(resident_id, message)
    if not kind:
        return []
    message_id = str(message.get("message_id") or "")
    created_at = str(message.get("created_at") or "") or None
    if kind == "question_set":
        decoded = decode_question_content(message.get("content_parts") or [], resident_id, message_id)
        slot = question_set({**message, "content_parts": decoded})["answer_message_id"]
        requests = [(slot, "")]
    else:
        requests = [(part["result_segment_id"], part["execution_id"])
                    for part in message["content_parts"] if part.get("type") == "tool_call"
                    and part.get("tool_name") in INTERACTIVE_TOOL_NAMES
                    and part.get("execution_id") and part.get("result_segment_id")]
    if recipients is None:
        recipients = asked_users(resident_id, message, repository)
    return [
        storage.Recipient(user, resident_id, message_id, place, slot, kind, created_at,
                          execution, message.get("reply_to_message_id") or "")
        for user, place in recipients.items()
        for slot, execution in requests
    ]


@dataclass
class Pending:
    resident_id: str
    message: dict
    rows: list[storage.Recipient] | None

    def write(self, c, *, replace=False):
        message_id = self.message["message_id"]
        if replace:
            storage.close_message(c, self.resident_id, message_id)
        if self.message.get("role") == "user":
            # The occurrence of the answer in the trace closes this exact slot.
            storage.close_slot(c, self.resident_id, message_id, native=False)
        if self.rows is None:
            key = (self.resident_id, message_id)
            previous = tasks.current(c, tasks.REPAIR, key, writing=True)
            if previous and previous["state"] != "queued":
                tasks.close(c, previous)
                previous = None
            if not previous:
                tasks.admit(c, tasks.REPAIR, key, {})
            return
        rows = self.rows
        if rows and rows[0].kind == "question_set" and replace:
            from .resident.conversation_stream import get_repository
            repo = get_repository()
            slot = (self.resident_id, rows[0].slot)
            if repo.messages.closed_answer_slots(c, [slot]) or repo.agent_data.trace_chat_messages_many([slot]):
                rows = []
        storage.record(c, rows)
        executions = {p.get("execution_id") for p in self.message.get("content_parts") or ()
                      if p.get("type") in {"tool_call", "tool_result"} and p.get("tool_name") in INTERACTIVE_TOOL_NAMES}
        if executions:
            for execution in sorted(filter(None, executions)):
                settle_native(c, self.resident_id, execution_id=execution)


def prepare(resident_id: str, message: Mapping[str, Any], repository: Any) -> Pending:
    """The index change of an Agent message, worked out before its write transaction.

    The message is delivered whatever happens here; a failure leaves a repair
    task for the Society task worker.
    """

    message_id = str(message.get("message_id") or "")
    try:
        return Pending(resident_id, message, rows_for(resident_id, message, repository))
    except Exception:  # noqa: BLE001 - delivery must not depend on this index; the repair row recovers it
        LOGGER.exception("could not index the questions of %s/%s; left for repair", resident_id, message_id)
        return Pending(resident_id, message, None)


def restore_source(connection, resident_id, message_id, repository, *, recipients=None):
    """Recompute the durable recipients of a stored message inside its writer fence."""
    from .resident import record_domain

    storage.close_message(connection, resident_id, message_id)
    message = repository.message(resident_id, message_id)
    if message is None:
        return []
    rows = rows_for(resident_id, message, repository, recipients=recipients)
    kept = []
    for row in rows:
        place = record_domain.find_resident(row.resident_id)
        if place is None:
            continue
        if row.kind == "question_set":
            # A queued, subsequently withdrawn answer can still leave a question open.
            slot = (resident_id, row.slot)
            if (repository.messages.closed_answer_slots(connection, [slot])
                    or repository.agent_data.trace_chat_messages_many([slot])):
                continue
            states = {(resident_id, message_id): "open"}
        else:
            states = None
            parts = repository.tool_status_messages([dict(message)], resident_id=resident_id)[0]["content_parts"]
            if not any(p.get("result_segment_id") == row.slot and p.get("type") == "tool_call"
                       and p.get("status", "pending") == "pending" for p in parts):
                continue
        if _waiting(row._asdict(), place, repository, states):
            kept.append(row)
    storage.record(connection, kept)
    return kept


def _native_waiting(holder: str, message: Mapping[str, Any], repository: Any) -> bool:
    current = repository.tool_status_messages([dict(message)], resident_id=holder)[0]
    return any(
        part.get("type") == "tool_call" and part.get("tool_name") in INTERACTIVE_TOOL_NAMES
        and str(part.get("status") or "pending") == "pending"
        for part in current.get("content_parts") or []
    )


def _waiting(row: Mapping[str, Any], place_record: Mapping[str, Any] | None, repository: Any,
             question_states: Mapping[tuple[str, str], str] | None = None,
             relay_replies: Mapping[tuple[str, str], Any] | None = None) -> bool:
    """Whether the asking message still waits, as its holder and the place it opens at see it now."""

    from .family import facade as family_facade

    holder, message_id, place = str(row["source_resident_id"]), str(row["source_message_id"]), str(row["resident_id"])
    if place_record is None:
        return False
    if place != holder:
        # The facade must still show this member message, through a relay it keeps.
        found = (family_facade.relayed_reply(place_record, message_id) if relay_replies is None
                 else relay_replies.get((place, message_id)))
        if found is None or found["worker_id"] != holder:
            return False
        if row["kind"] != "question_set" and family_facade.project_input_state(
                place_record, found["request_message_id"], {}).get("state") == "cancelled":
            return False
    if row["kind"] == "question_set":
        if question_states is None:
            question_states = repository.question_set_states([(holder, message_id)])
        return question_states.get((holder, message_id)) == 'open'
    message = repository.message(holder, message_id)
    return message is not None and _native_waiting(holder, message, repository)


def settle_native(connection, holder, *, input_id="", execution_id="", cancelled=False):
    """Recheck native slots touched by an Execution, request answer or input cancellation."""
    from .resident.conversation_stream import get_repository
    from .resident import record_domain
    from .family import facade

    if execution_id:
        where, params = "source_resident_id=%s AND execution_id=%s", (holder, execution_id)
    else:
        where, params = "source_resident_id=%s AND input_id=%s", (holder, input_id)
        if cancelled:
            where += " OR (resident_id=%s AND source_resident_id<>resident_id)"
            params += (holder,)
    rows = connection.execute(
        f"SELECT * FROM {storage.TABLE} WHERE execution_id<>'' AND ({where}) FOR UPDATE", params
    ).fetchall()
    if not rows:
        return
    repo = get_repository()
    statuses = {}
    for row in rows:
        source, mid, place = row["source_resident_id"], row["source_message_id"], row["resident_id"]
        key = (source, mid)
        if key not in statuses:
            message = repo.message(source, mid)
            parts = repo.tool_status_messages([message], resident_id=source)[0]["content_parts"] if message else []
            statuses[key] = {p["result_segment_id"] for p in parts if p.get("type") == "tool_call"
                             and p.get("tool_name") in INTERACTIVE_TOOL_NAMES and p.get("status", "pending") == "pending"}
        if row["slot"] not in statuses[key]:
            storage.close_slot(connection, source, row["slot"], native=True)
        elif cancelled and source != place:
            if holder == source:
                # The cancelled member input owns this reply, even if its facade
                # input already has a terminal state and emits no second change.
                remove = row["input_id"] == input_id
            else:
                rec = record_domain.find_resident(place)
                relay = facade.relayed_reply(rec, mid) if rec else None
                remove = not relay or relay["worker_id"] != source or relay["request_message_id"] == input_id
            if remove:
                connection.execute(f"DELETE FROM {storage.TABLE} WHERE source_resident_id=%s "
                                   "AND source_message_id=%s AND resident_id=%s AND execution_id<>''",
                                   (source, mid, place))


def _may_answer(record: Mapping[str, Any], kind: str, actor: str) -> bool:
    """The User may open the Conversation there and give the answer it takes."""

    from management_portal import permission_system
    from .resident import access as resident_access

    arguments = {"resident_id": record.get("resident_id")}
    if not permission_system.allows(actor, "GetConversation", arguments):
        return False
    if kind == "question_set":
        return (resident_access.resident_deliverable_to_actor(dict(record), actor)
                and permission_system.allows(actor, "DeliverMessage", arguments))
    return (resident_access.can_manage_resident(dict(record), actor)
            and permission_system.allows(actor, "AnswerResidentRequest", arguments))


def list_user_pending_requests(actor: str, *, related_resident_id: str = "") -> dict[str, list[dict[str, Any]]]:
    """``{"requests": [...]}``: every question waiting for the calling User's answer that they may answer, oldest first.

    A pending attribution repair is reported to the caller.
    """

    from .resident import catalog as resident_catalog, conversation_stream as resident_conversation_stream
    from .state_store import get_lineage_data_store

    user = canonical_actor_id(actor)
    if not user or actor_principal(user).kind != "user":
        return {"requests": []}
    store = get_lineage_data_store()
    repository = resident_conversation_stream.get_repository()
    started = time.perf_counter()
    restriction = ""
    parameters = [_user_key(user)]
    if related_resident_id:
        restriction = " AND (resident_id=%s OR source_resident_id=%s)"
        parameters.extend((related_resident_id, related_resident_id))
    with store.database.read() as connection:
        if connection.execute(
            f"SELECT 1 FROM {tasks.table()} WHERE kind=%s AND state IN {tasks.ACTIVE} LIMIT 1",
            (tasks.REPAIR,),
        ).fetchone():
            raise PendingRepair("待答问题索引暂不可用")
        rows = connection.execute(
            f"SELECT DISTINCT user_id, source_resident_id, source_message_id, resident_id, "
            f"kind, created_at FROM {storage.TABLE} WHERE user_id=%s{restriction} ORDER BY created_at, source_message_id",
            parameters,
        ).fetchall()
    indexed = time.perf_counter()
    question_states = repository.question_set_states([
        (str(row['source_resident_id']), str(row['source_message_id']))
        for row in rows if row['kind'] == 'question_set'
    ], reuse_slots=True)
    questions_read = time.perf_counter()
    # Recheck current state, including answers that are waiting in the Mailbox.
    candidates = [row for row in rows if row['kind'] != 'question_set' or question_states.get(
        (str(row['source_resident_id']), str(row['source_message_id']))
    ) == 'open']
    # Authorization and relay validation need identity/configuration/Family
    # roles, not Workspace filesystem projections. Keep this snapshot local to
    # one refresh; permissions are still checked afresh on every read.
    records = {record['resident_id']: record for record in
               resident_catalog.get_catalog().get_identity_records(
                   dict.fromkeys(str(row['resident_id']) for row in candidates))}
    from .family import facade as family_facade
    records_read = time.perf_counter()
    by_place: dict[str, list[str]] = {}
    for row in candidates:
        if row['resident_id'] != row['source_resident_id']:
            by_place.setdefault(str(row['resident_id']), []).append(str(row['source_message_id']))
    relay_replies = family_facade.relayed_replies_many(records, by_place) if by_place else {}
    relays_read = time.perf_counter()
    auth_seconds = 0.0
    answerable: dict[tuple[str, str], bool] = {}
    result: list[dict[str, Any]] = []
    for row in candidates:
        place = str(row["resident_id"])
        place_record = records.get(place)
        try:
            waiting = _waiting(row, place_record, repository, question_states, relay_replies)
        except KeyError:
            waiting = False
        if not waiting:
            continue
        permission_key = (place, str(row['kind']))
        if permission_key not in answerable:
            auth_started = time.perf_counter()
            answerable[permission_key] = _may_answer(place_record, row['kind'], user)
            auth_seconds += time.perf_counter() - auth_started
        if not answerable[permission_key]:
            continue
        created_at = row["created_at"]
        result.append({
            "key": request_key(row["source_resident_id"], row["source_message_id"]),
            "source_resident_id": row["source_resident_id"],
            "source_message_id": row["source_message_id"],
            "resident_id": place,
            "message_id": row["source_message_id"],
            "kind": row["kind"],
            "created_at": created_at.isoformat() if hasattr(created_at, "isoformat") else str(created_at),
            "title": str(place_record.get("title") or ""),
        })
    ended = time.perf_counter()
    if ended - started >= 0.25:
        LOGGER.warning(
            'Pending requests read slow rows=%d places=%d family_rows=%d permission_keys=%d '
            'total_ms=%.1f index_ms=%.1f questions_ms=%.1f records_ms=%.1f '
            'relay_ms=%.1f filter_ms=%.1f auth_ms=%.1f',
            len(rows), len(records), sum(map(len, by_place.values())), len(answerable),
            (ended-started)*1000, (indexed-started)*1000,
            (questions_read-indexed)*1000, (records_read-questions_read)*1000,
            (relays_read-records_read)*1000, (ended-relays_read-auth_seconds)*1000, auth_seconds*1000,
        )
    return {"requests": result}
