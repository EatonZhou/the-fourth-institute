"""Messages of a Resident Conversation: committing, appending, reading and updating them."""
from __future__ import annotations

import copy
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from management_common.provider.interactions import INTERACTIVE_TOOL_NAMES, interactive_calls, resolve_tool_statuses
from management_portal.execution import transaction_facts
from management_portal.execution.agent_data_contract import chat_segment_id

from .conversation_events import ConversationEvents
from .conversation_records import DISPLAY_FIELDS, MESSAGE_APPENDED, MESSAGE_UPDATED, immutable_message_fields, message_for_storage, message_from_storage, message_header, protocol_message, required_message_id, required_resident_id
from . import message_contract as resident_message_contract
from ..domain_ports import resident_domain_port
from ..state_store import LineageDataStore


def _group_member_ids(message: Mapping[str, Any]) -> list[str]:
    """The members a Mailbox group message carries, in order; none for any other message."""

    if message.get("role") != "user":
        return []
    return [
        str(member.get("message_id") or "")
        for part in message.get("content_parts") or []
        if isinstance(part, Mapping) and part.get("type") == "mailbox"
        for member in part.get("members") or []
        if isinstance(member, Mapping) and member.get("message_id")
    ]


def read_stored_message(chat, mailbox_entry, resident_id, message_id):
    """Read the Chat, Mailbox, then consumed group in the Conversation's order."""
    stream_id = required_resident_id(resident_id)
    target = str(message_id or "").strip()
    if not target:
        return None
    shown = chat.chat_message(stream_id, target)
    if shown is not None:
        return shown
    waiting = mailbox_entry(stream_id, target)
    stored = (waiting or {}).get("message") or {}
    if isinstance(stored.get("content_parts"), list):
        return stored
    return chat.group_source_message(stream_id, target)


def validate_stored_message_identity(chat_ancestors, stored, public_input, *, metadata=None):
    """Check immutable acceptance ancestry and return the current public view."""
    public = message_from_storage(stored)
    if metadata is not None and (stored.get('metadata') or {}) != metadata:
        raise resident_message_contract.MessageIdentityConflict('Message business metadata is immutable')
    expected = immutable_message_fields(public_input)
    if immutable_message_fields(public) == expected:
        return public
    # Harness preparation may replace the displayed input. Compare against
    # the original envelope using the same ancestry as ordinary acceptance.
    if stored.get("segment_id") and public_input["role"] == "user":
        for ancestor in chat_ancestors(str(stored["segment_id"]), str(public_input["message_id"])):
            if immutable_message_fields(message_from_storage(ancestor)) == expected:
                return public
    raise resident_message_contract.MessageIdentityConflict(
        f"Conversation message identity refers to different immutable content: {public_input['message_id']}"
    )


class PreparedInputChanged(ValueError):
    """The prepared immutable input no longer names the current occurrence."""


@dataclass(frozen=True)
class PreparedUserMessage:
    resident_id: str
    message: dict[str, Any]
    existing_segment_id: str
    waiting: dict[str, Any] | None
    members: list[dict[str, Any]]


class ConversationMessages:
    """The messages of each Resident Conversation: accepted into its Mailbox, delivered into its trace."""

    def __init__(
        self,
        state_store: LineageDataStore,
        agent_data,
        events: ConversationEvents,
    ) -> None:
        self.state_store = state_store
        self.agent_data = agent_data
        self.events = events

    def commit_user_message(
        self,
        resident_id: object,
        message: Mapping[str, Any],
        *,
        activated_at: str = "",
    ) -> dict[str, Any]:
        if protocol_message(message)["role"] != "user":
            raise ValueError("Only user messages use the intake commit protocol")
        return self.append_message(
            resident_id,
            message,
            activated_at=activated_at,
        )

    @staticmethod
    def acceptance_envelope(message):
        """Canonical envelope for both first admission and an existing pending item."""
        public_input = protocol_message(message)
        if public_input["role"] != "user":
            raise ValueError("Only user messages use the intake acceptance protocol")
        public_input.pop("activated_at", None)
        payload = message_for_storage(public_input, private_fields=message)
        return public_input, payload

    def accept_user_message(
        self,
        resident_id: object,
        message: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Keep a Message that waits in the Mailbox; it enters the trace when it is delivered."""

        stream_id = required_resident_id(resident_id)
        public_input, payload = self.acceptance_envelope(message)
        message_id = str(public_input["message_id"])
        shown = self.agent_data.chat_message(stream_id, message_id)
        if shown is not None:
            return self._validate_stored_message_identity(shown, public_input, metadata=message.get('metadata', {}))
        # A member a delivered group consumed comes back only with that
        # group (a requeued group) and waits under it, in its place, following
        # the group until it ends, like the members of any delivered group.
        group_id = self.state_store.mailboxes.input_groups(stream_id, [message_id]).get(message_id, "")
        members = self.state_store.mailboxes.group_members([(stream_id, group_id)])[(stream_id, group_id)] if group_id else []
        position = members.index(message_id) if message_id in members else 0
        with self.events.protocol_scope(stream_id, transactional=True), self.state_store.database.transaction() as connection:
            stored, _inserted = self.state_store.mailbox_accept(
                stream_id, payload, group_id=group_id, position=position,
            )
            # Identity conflicts roll back both the acceptance and consumption.
            accepted = self._validate_stored_message_identity(stored, public_input, metadata=message.get('metadata', {}))
            from management_portal.resources.upload_consumption import consume_message
            consume_message(message, owner_id=stream_id, connection=connection)
        return accepted

    def validate_message_identity(
        self,
        resident_id: object,
        message: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Validate an idempotent replay without mutating the stream or storage."""

        public_input = protocol_message(message)
        stored = self.stored_message(resident_id, public_input["message_id"])
        if stored is None:
            raise KeyError(str(public_input["message_id"]))
        return self._validate_stored_message_identity(stored, public_input, metadata=message.get('metadata', {}))

    def validate_delivery(self, resident_id, message, *, restore_signature=False):
        """Resolve the owner once for both historical origin and immutable ancestry."""
        stored = self.stored_message(resident_id, message["message_id"])
        if stored is None:
            return False
        existing = message_from_storage(stored)
        if restore_signature:
            from .conversation_records import restore_replay_signature
            restore_replay_signature(message, existing)
        candidate = {**message, "created_at": existing.get("created_at") or ""}
        self._validate_stored_message_identity(stored, protocol_message(candidate), metadata=message.get("metadata", {}))
        return True

    def _validate_stored_message_identity(
        self, stored: Mapping[str, Any], public_input: Mapping[str, Any], *, metadata=None,
    ) -> dict[str, Any]:
        """Check the accepted input's immutable ancestry, returning its current view."""
        return validate_stored_message_identity(
            self.agent_data.chat_message_ancestors, stored, public_input, metadata=metadata,
        )

    def execution_content_parts(
        self,
        resident_id: object,
        execution_id: str,
        content_parts: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        stream_id = required_resident_id(resident_id)
        parts = copy.deepcopy([dict(part) for part in content_parts])
        identity_fields = (
            "type", "tool_name", "segment_id", "result_segment_id",
            "execution_id", "request_id", "thread_id", "turn_id", "item_id",
            "is_blocking", "status",
        )
        for index, part in enumerate(parts):
            if part.get("type") in {"native_turn", "resource_changes", "subagent_run"}:
                source = self.agent_data.operation_record(str(part.get("segment_id") or ""))
                canonical = source.get("content") or {}
                segment_type = "model" if part["type"] == "native_turn" else "artifact"
                if (source.get("created_by_agent_id") != stream_id or source.get("execution_id") != execution_id
                        or source.get("segment_type") != segment_type or canonical.get("type") != part["type"]
                        or any(canonical.get(key) != part.get(key) for key in ("segment_id", "execution_id", "thread_id", "turn_id"))):
                    raise ValueError("turn artifact must reference its own canonical Segment")
                parts[index] = copy.deepcopy(canonical)
                continue
            if part.get("tool_name") not in INTERACTIVE_TOOL_NAMES:
                continue
            source = self.agent_data.segment(str(part.get("segment_id") or ""))
            canonical = source.get("content")
            if (
                not execution_id
                or source.get("segment_type") != "tool"
                or source.get("created_by_agent_id") != stream_id
                or source.get("execution_id") != execution_id
                or part.get("execution_id") != execution_id
                or part.get("type") not in {"tool_call", "tool_result"}
                or not isinstance(canonical, Mapping)
                or not canonical.get("request_id")
                or any(canonical.get(key) != part.get(key) for key in identity_fields)
            ):
                raise ValueError("tool projection must reference its own canonical Execution Segment")
            parts[index] = copy.deepcopy(dict(canonical))
        return parts

    def prepare_user_message(self, resident_id, message) -> PreparedUserMessage:
        """Read and prove immutable provenance before the Resident state scope.

        The caller must revalidate the exact queued item/group under its state
        lock. append_message additionally fences the current Chat occurrence.
        """
        stream_id = required_resident_id(resident_id)
        message = copy.deepcopy(dict(message))
        public = protocol_message(message)
        public.pop('activated_at', None)
        if public['role'] != 'user':
            raise ValueError('Only user input can be prepared')
        existing = self.agent_data.chat_message(stream_id, public['message_id'])
        if existing is not None:
            self._validate_stored_message_identity(existing, public)
        waiting = self.state_store.mailbox_entry(stream_id, public['message_id'])
        stored = (waiting or {}).get('message') or {}
        if stored.get('content_parts') is not None:
            self._validate_stored_message_identity(stored, public)
        payload = message_for_storage(public, private_fields={**stored, **message})
        return PreparedUserMessage(stream_id, message, str((existing or {}).get('segment_id') or ''),
                                   copy.deepcopy(waiting), self._group_members(stream_id, payload))

    def commit_prepared_user_message(self, prepared, *, activated_at=''):
        # Fence the occurrence read and commit together against other Chat
        # writers. The scope is reentrant when append enters its writer path.
        with self.events.protocol_scope(prepared.resident_id, transactional=False):
            return self.append_message(prepared.resident_id, prepared.message,
                                       activated_at=activated_at, _prepared=prepared)

    def append_terminal_notice(self, resident_id: str, message: Mapping[str, Any]) -> dict[str, Any]:
        """Keep the first Portal notice in this Chat, including on concurrent finalization."""
        if message.get("role") != "system" or message.get("author_id") != "portal" or message.get("harness_input"):
            raise ValueError("Terminal notice must be a Portal-generated system message")
        with self.events.protocol_scope(resident_id, transactional=False):
            return self.append_message(resident_id, message, _terminal_notice=True)

    def append_message(
        self,
        resident_id: object,
        message: Mapping[str, Any],
        *,
        activated_at: str = "",
        _prepared: PreparedUserMessage | None = None,
        _terminal_notice: bool = False,
    ) -> dict[str, Any]:
        """Deliver a message: put it at the end of the Resident's trace, and so of its Chat.

        A message that waited in the Mailbox leaves it; one already delivered
        returns its current version. A Mailbox group consumes its member
        occurrences and keeps their ancestry outside the current trace.
        """

        stream_id = required_resident_id(resident_id)
        public_input = protocol_message(message)
        public_input.pop("activated_at", None)
        message_id = str(public_input["message_id"])

        def check(stored: Mapping[str, Any] | None) -> None:
            if _prepared is not None:
                return
            if stored is not None:
                self._validate_stored_message_identity(stored, public_input)

        # Fully committed replays are reads, not another protocol transaction.
        # A message without its durable event still enters the single writer
        # below, so recovery of a partially committed append is unchanged.
        existing = self.agent_data.chat_message(stream_id, message_id)
        if (_terminal_notice and existing is not None and existing.get("role") == "system"
                and existing.get("author_id") == "portal" and not existing.get("harness_input")):
            public = message_from_storage(existing)
            if immutable_message_fields(public) != immutable_message_fields(public_input):
                logging.getLogger(__name__).warning(
                    "Keeping previously delivered terminal notice after replay changed its content "
                    "(resident=%s message=%s)", stream_id, message_id,
                )
            # A partial commit finishes its missing event using the original notice.
            public_input = public
            message = existing
        if _prepared is not None and (
                _prepared.resident_id != stream_id
                or _prepared.message != message
                or str((existing or {}).get('segment_id') or '') != _prepared.existing_segment_id):
            raise PreparedInputChanged('Conversation input changed after preparation')
        if (existing is not None
                and str(message.get("execution_id") or "")
                and existing.get("execution_id") == message.get("execution_id")
                and str(existing.get("segment_id") or "") != chat_segment_id(stream_id, message_id)
                and ((public_input["role"] == "agent" and existing.get("author_id") == stream_id)
                     or (public_input["role"] == "system" and existing.get("harness_input")
                         and existing.get("harness_input") == message.get("harness_input")))
                and self.agent_data.has_segment(str(existing["segment_id"]))):
            # Execution's display event announces already collected content.
            # Use that current version, including any Harness transformation.
            public_input = protocol_message(message_from_storage(existing))
            public_input.pop("activated_at", None)
        check(existing)
        if existing is not None:
            with self.state_store.database.read() as connection:
                if self.events.event_exists(connection, stream_id, MESSAGE_APPENDED, message_id):
                    # A requeued message that ran again leaves the Mailbox now.
                    waiting = _prepared.waiting if _prepared else self.state_store.mailbox_entry(stream_id, message_id)
                    if waiting is not None and waiting["place"] == "pending":
                        self.state_store.mailbox_forget(stream_id, [message_id], places=("pending",))
                    return message_from_storage(existing)

        with self.events.protocol_scope(stream_id, transactional=False):
            waiting = _prepared.waiting if _prepared else self.state_store.mailbox_entry(stream_id, message_id)
            waiting_message = (waiting or {}).get("message") or {}
            check(waiting_message if waiting_message.get("content_parts") is not None else None)
            # What the Mailbox kept (a business reference) stays with the message.
            payload = message_for_storage(
                public_input, private_fields={**waiting_message, **dict(message)},
            )
            members = _prepared.members if _prepared else self._group_members(stream_id, payload)
            shown = self.agent_data.append_conversation_message(
                stream_id, payload, members=members, activated_at=activated_at,
            )
            public = message_from_storage(shown)
            asked = resident_domain_port.prepare_pending_questions(stream_id, public, self)

            def write(connection: Any) -> None:
                self.events.record_event(
                    connection,
                    stream_id,
                    MESSAGE_APPENDED,
                    {"message": message_header(public)},
                    subject_id=message_id,
                    once=True, message=shown,
                )
                asked.write(connection)
                from management_portal.resources.upload_consumption import consume_message
                consume_message(message, owner_id=stream_id, connection=connection)
                self.state_store.mailbox_forget(
                    stream_id, [message_id, *(str(item["message_id"]) for item in members)],
                    connection=connection,
                )

            self.state_store.database.write(write)
        return public

    def _group_members(self, resident_id: str, message: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The members a Mailbox group message delivers, each marked with its group."""

        group_id = str(message.get("message_id") or "")
        member_ids = _group_member_ids(message)
        if not member_ids:
            return []
        waiting = {
            entry["message_id"]: entry["message"]
            for entry in self.state_store.mailbox_entries([resident_id], message_ids=member_ids)
        }
        members: list[dict[str, Any]] = []
        for member_id in member_ids:
            stored = waiting.get(member_id)
            if not isinstance(stored, Mapping) or not isinstance(stored.get("content_parts"), list):
                stored = (self.agent_data.chat_message(resident_id, member_id)
                          or self.agent_data.group_source_message(resident_id, member_id))
                if stored is None:
                    raise ValueError(f"Mailbox group {group_id} lost its member {member_id}")
            members.append(message_for_storage(
                {key: value for key, value in stored.items() if key != "activated_at"},
                private_fields={**stored, "grouped_into_message_id": group_id},
            ))
        return members

    @staticmethod
    def closed_answer_slots(connection, slots):
        rows = connection.execute(
            "SELECT e.resident_id,e.subject_id AS answer_message_id FROM conversation_events e "
            "JOIN unnest(%s::text[],%s::text[]) requested(resident_id,answer_message_id) "
            "ON (e.resident_id,e.subject_id)=(requested.resident_id,requested.answer_message_id) "
            "WHERE e.event_type='conversation.message.updated' AND e.payload_json @> '{\"question_card_closed\":true}'",
            ([resident for resident, _ in slots], [mid for _, mid in slots]),
        ).fetchall()
        return {(row["resident_id"], row["answer_message_id"]) for row in rows}

    def project_question_closures(self, resident_id, messages):
        cards = [(part["answer_message_id"], part) for message in messages
                 for part in message.get("content_parts") or []
                 if part.get("type") == "async_questions" and part.get("answer_message_id")]
        if cards:
            with self.state_store.database.read() as connection:
                closed = self.closed_answer_slots(connection, [(resident_id, mid) for mid, _ in cards])
            for mid, part in cards:
                if (resident_id, mid) in closed:
                    part["state"] = "closed"

    def tool_status_messages(self, messages: list[dict[str, Any]], *, resident_id: str) -> list[dict[str, Any]]:
        self.project_question_closures(resident_id, messages)
        self.project_tool_statuses((resident_id, message) for message in messages)
        return messages

    def project_tool_statuses(self, replies):
        """Resolve interactive tools in one read, checking each reply's original author."""
        resolve_tool_statuses(
            ((rid, part) for rid, message in replies if message.get("role") == "agent"
             for part in interactive_calls(message.get("content_parts"))),
            self.agent_data.interactive_tool_facts,
        )

    def message(self, resident_id: object, message_id: object) -> dict[str, Any] | None:
        stored = self.stored_message(resident_id, message_id)
        return message_from_storage(stored) if stored is not None else None

    def stored_message(self, resident_id: object, message_id: object) -> dict[str, Any] | None:
        """A message of the Resident's Chat, or one waiting in its Mailbox."""

        return read_stored_message(self.agent_data, self.state_store.mailbox_entry, resident_id, message_id)

    def waiting(self, resident_id: object, message_id: object) -> bool:
        """Whether the message waits in the Resident's Mailbox (accepted, not delivered)."""

        return self.state_store.mailbox_entry(required_resident_id(resident_id), str(message_id or "").strip()) is not None

    def selected_messages(self, resident_id: object, message_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Public projection for an exact set of IDs in one conversation."""
        if not message_ids:
            return {}
        owner = required_resident_id(resident_id)
        stored = self.stored_messages_many([(owner, mid) for mid in message_ids])
        return {mid: message_from_storage(item) for (_, mid), item in stored.items()}

    def stored_messages_many(self, requests: Sequence[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
        """Selected stored messages across holders; trace, Mailbox and consumed-group precedence is preserved."""
        wanted = list(dict.fromkeys(requests))
        found = self.agent_data.trace_chat_messages_many(wanted)
        found.update(self._missing_messages(set(wanted).difference(found)))
        return found

    def stored_message_keys(self, requests):
        """Presence has the same trace, Mailbox and group precedence as a body read."""
        wanted = list(dict.fromkeys(requests))
        found = self.agent_data.trace_message_ordinals(wanted)
        return set(found).union(self._missing_messages(set(wanted).difference(found)))

    def _missing_messages(self, missing):
        found = {}
        if missing:
            for entry in self.state_store.mailbox_entries(list({owner for owner, _ in missing}),
                                                         message_ids=list({message for _, message in missing})):
                message = entry.get('message') or {}
                key = (entry['resident_id'], entry['message_id'])
                if key in missing and isinstance(message.get('content_parts'), list):
                    found[key] = message
            missing = missing.difference(found)
            if missing:
                found.update(self.agent_data.group_source_messages_many(list(missing)))
        return found

    def delivery_facts(self, connection, resident_id, message_ids, *, settlement=False):
        """Resolve addresses in stored_message order on the event writer's transaction."""
        finals, headers, grouped = transaction_facts.chat_delivery(
            connection, resident_id, message_ids, settlement=settlement,
        )
        missing = [mid for mid in message_ids if mid not in headers]
        if missing:
            for entry in self.state_store.mailbox_entries([resident_id], message_ids=missing):
                message = entry.get("message") or {}
                if isinstance(message.get("content_parts"), list):
                    headers[entry["message_id"]] = message
            for mid, header in grouped.items():
                headers.setdefault(mid, header)
        return finals, headers

    def message_business_ref(self, resident_id: object, message_id: object) -> str:
        """The business record a delivered Message belongs to; empty when none was given."""

        connection = self.state_store.database._current_connection()
        if connection is not None and connection.in_transaction:
            # Relay verification walks the same event transaction, including outer facades.
            mid = str(message_id or "").strip()
            stream_id = required_resident_id(resident_id)
            if not mid:
                return ""
            _, headers = self.delivery_facts(connection, stream_id, [mid])
            stored = headers.get(mid)
        else:
            stored = self.stored_message(resident_id, message_id)
        return str((stored or {}).get("business_ref") or "").strip()

    def public_message(
        self,
        resident_id: object,
        message_id: object,
    ) -> dict[str, Any]:
        stored = self.message(resident_id, message_id)
        if stored is None:
            raise KeyError(str(message_id or ""))
        return stored

    def artifact(
        self,
        resident_id: object,
        artifact_id: object,
    ) -> dict[str, Any]:
        target = str(artifact_id or "").strip()
        suffix = ":provider_response"
        if not target.endswith(suffix):
            raise KeyError(target)
        message_id = target[:-len(suffix)]
        stored = self.stored_message(resident_id, message_id)
        response = stored.get("provider_response") if stored else None
        if not isinstance(response, Mapping):
            raise KeyError(target)
        return {
            "artifact_id": target,
            "media_type": "application/json",
            "value": copy.deepcopy(dict(response)),
        }

    def subagent_run(
        self,
        resident_id: object,
        trace_ref: object,
        *,
        offset: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        """The steps of one subagent run of the Resident, from the run's own trace (its key ``trace_ref``)."""

        from management_common.provider.subagent_runs import trace_steps

        key = str(trace_ref or "").strip()
        if not key:
            raise KeyError(key)
        child_id = self.agent_data.subagent_id(required_resident_id(resident_id), key)
        sequence_id = self.agent_data.trace_sequence_id(child_id) if self.agent_data.agent(child_id) else ""
        if not sequence_id:
            raise KeyError(key)
        page = self.agent_data.read_sequence(sequence_id, offset=offset, limit=limit)
        return {
            "trace_ref": key,
            "total": int(page.get("total") or 0),
            "offset": int(page.get("offset") or 0),
            "updated_at": str(page.get("updated_at") or ""),
            "steps": trace_steps(page.get("segments") or [], offset=int(page.get("offset") or 0)),
        }

    def announce_message_changed(self, resident_id: object, message_id: object, *, closed_slot: str = "") -> None:
        """Tell readers a message's derived state changed (a question answered or closed); its body stays."""

        stream_id = required_resident_id(resident_id)
        public = self.message(stream_id, message_id)
        if public is None:
            return
        with self.events.protocol_scope(stream_id, transactional=True):
            def write(connection):
                if closed_slot:
                    from ..user_pending_question_storage import close_slot
                    close_slot(connection, stream_id, closed_slot, native=True)
                self.events.record_event(connection, stream_id, MESSAGE_UPDATED,
                                         {"message": message_header(public)}, subject_id=str(message_id))
            self.state_store.database.write(write)

    def update_message(
        self,
        resident_id: object,
        message_id: object,
        *,
        message: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Replace a delivered message where it stands in the trace by a new version of it."""

        stream_id = required_resident_id(resident_id)
        target = str(message_id or "").strip()
        if not target:
            raise ValueError("Conversation message update requires message_id")
        with self.events.protocol_scope(stream_id, transactional=False):
            replacement = protocol_message(message or {})
            if required_message_id(replacement) != target:
                raise ValueError("Conversation message update identity changed")
            stored = self.agent_data.chat_message(stream_id, target) or {}
            # Display fields come from the new version; other private fields stay.
            fields = {**stored, **{key: message[key] for key in DISPLAY_FIELDS if message.get(key)}}
            persisted = self.agent_data.update_chat_message(
                stream_id,
                target,
                message_for_storage(replacement, private_fields=fields),
            )
            public = message_from_storage(persisted)
            asked = resident_domain_port.prepare_pending_questions(stream_id, public, self)

            def write(connection: Any) -> Any:
                asked.write(connection, replace=True)
                return self.events.record_event(
                    connection,
                    stream_id,
                    MESSAGE_UPDATED,
                    {"message": message_header(public)},
                    subject_id=target, message=persisted,
                )

            event = self.state_store.database.write(write)
        return {**event, "payload": {"message": public}} if event else {}
