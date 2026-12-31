"""The ordered event log of each Resident Conversation, its cursor and its readers."""
from __future__ import annotations

from ..domain_ports import resident_domain_port
import copy
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from management_common.database.time import iso_time
from management_common.location_records import located_record

from management_common.clock import utc_now_iso_millis as utc_now

from .. import invariant_locks
from ..graph.input_transitions import input_state_changed_in
from .conversation_records import CONTEXT_CLEARED, INPUT_STATE_CHANGED, MESSAGE_APPENDED, MESSAGE_UPDATED, QUEUE_CHANGED, RESIDENT_CONVERSATION_SCHEMA, RUNTIME_SETTINGS_CHANGED, TERMINAL_INPUT_STATES, compact_json, final_reply, message_from_storage, required_resident_id
from ..state_store import LineageDataStore

if TYPE_CHECKING:
    from .conversation_stream import ResidentConversationRepository
    from .unread import Settlement


class ConversationEvents:
    """The ordered event log of each Resident Conversation, its cursor and its readers."""

    def __init__(
        self,
        state_store: LineageDataStore,
        agent_data,
        repository: "ResidentConversationRepository",
    ) -> None:
        self.state_store = state_store
        self.agent_data = agent_data
        self.repository = repository

    @contextmanager
    def protocol_scope(self, resident_id: str, *, transactional=True):
        """Serialize short Conversation commits independently of Resident jobs."""
        with invariant_locks.resident_conversation_lock(resident_id, transactional=transactional):
            yield

    def ensure_conversation(self, connection: Any, resident_id: str) -> None:
        row = connection.execute("""
            WITH active AS (
                SELECT resident_id FROM residents WHERE resident_id=%s FOR SHARE
            ), initialized AS (
                INSERT INTO conversation_states(resident_id)
                SELECT resident_id FROM active ON CONFLICT DO NOTHING
            )
            SELECT 1 FROM active
        """, (resident_id,)).fetchone()
        if row is None:
            raise KeyError(resident_id)

    @staticmethod
    def event_exists(
        connection: Any,
        resident_id: str,
        event_type: str,
        subject_id: str,
    ) -> bool:
        return connection.execute(
            'SELECT 1 FROM conversation_events WHERE resident_id = %s AND event_type = %s AND subject_id = %s LIMIT 1',
            (resident_id, event_type, subject_id),
        ).fetchone() is not None

    def record_event(
        self,
        connection: Any,
        resident_id: str,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        subject_id: str = "",
        once: bool = False,
        initial_input: bool = False,
        stored_payload: Mapping[str, Any] | None = None,
        settling: Settlement | None = None, message: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Allocate a cursor only for an event that actually enters the stream."""
        occurred_at = utc_now()
        value = payload.get("input_state") or {}
        queued = event_type == INPUT_STATE_CHANGED and value.get("state") == "queued"
        source = "SELECT resident_id FROM active"
        params = [resident_id]
        if initial_input:
            if once or not queued or not subject_id or value["message_id"] != subject_id:
                raise ValueError("Initial input requires a queued receipt for this message")
            # The unique receipt, not a prior lookup, owns admission. PostgreSQL
            # checks its parent FK at statement end, including a new stream.
            source = """
                INSERT INTO conversation_input_states(resident_id, message_id, state, updated_at)
                SELECT resident_id, %s, 'queued', %s FROM active
                ON CONFLICT (resident_id, message_id) DO NOTHING RETURNING resident_id
            """
            params.extend((subject_id, value["updated_at"]))
        elif once:
            # Message appends hold the Conversation lock across the existence check.
            source += """ WHERE NOT EXISTS (
                SELECT 1 FROM conversation_events e WHERE e.resident_id=active.resident_id
                AND e.event_type=%s AND e.subject_id=%s
            )"""
            params.extend((event_type, subject_id))
        params.extend((event_type, subject_id, occurred_at, compact_json(dict(stored_payload if stored_payload is not None else payload))))
        stream_columns = "resident_id, cursor"
        result = "SELECT saved.cursor FROM active LEFT JOIN saved USING (resident_id)"
        if queued:
            from ..family.maintenance_store import INPUT_MEMBERSHIPS

            # Read the actual intake state from RETURNING. A SELECT against
            # the table would still see the snapshot before the stream upsert.
            stream_columns += ", coalesce(state_json->>'intake_state', 'open') AS intake_state"
            result = f"""
                SELECT saved.cursor, advanced.intake_state, m.*, EXISTS (
                    SELECT 1 FROM resident_mailbox box WHERE box.resident_id=saved.resident_id
                      AND box.message_id=saved.subject_id AND box.place='info'
                ) AS held_info
                FROM active LEFT JOIN saved USING (resident_id)
                LEFT JOIN advanced USING (resident_id)
                LEFT JOIN ({INPUT_MEMBERSHIPS}) m ON m.resident_id=saved.resident_id
            """
        rows = connection.execute(f"""
            WITH active AS (
                SELECT resident_id FROM residents WHERE resident_id=%s FOR SHARE
            ), admitted AS ({source}), advanced AS (
                INSERT INTO conversation_states(resident_id, cursor)
                SELECT resident_id, 1 FROM admitted
                ON CONFLICT (resident_id) DO UPDATE SET cursor=conversation_states.cursor+1
                RETURNING {stream_columns}
            ), saved AS (
                INSERT INTO conversation_events(resident_id, cursor, event_type, subject_id, occurred_at, payload_json)
                SELECT resident_id, cursor, %s, %s, %s, %s FROM advanced
                RETURNING resident_id, cursor, subject_id
            )
            {result}
        """, params).fetchall()
        if not rows:
            raise KeyError(resident_id)
        row = rows[0]
        if row["cursor"] is None:
            return None
        return self._project_event(
            connection, resident_id, row["cursor"], event_type, payload, subject_id, occurred_at, settling, message,
            held_info=row["held_info"] if queued else None,
            memberships=[member for member in rows if member["family_id"]] if queued else None,
        )

    def append_at_cursor(
        self, connection: Any, resident_id: str, cursor: int, event_type: str,
        payload: Mapping[str, Any], *, subject_id: str = "",
        settling: Settlement | None = None, message: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Persist the event for a cursor advanced in this transaction."""
        occurred_at = utc_now()
        connection.execute(
            'INSERT INTO conversation_events(resident_id, cursor, event_type, subject_id, occurred_at, payload_json) VALUES (%s, %s, %s, %s, %s, %s)',
            (resident_id, cursor, event_type, subject_id, occurred_at, compact_json(dict(payload))),
        )
        return self._project_event(connection, resident_id, cursor, event_type, payload,
                                   subject_id, occurred_at, settling, message)

    def _project_event(self, connection, resident_id, cursor, event_type, payload, subject_id,
                       occurred_at, settling, message, *, held_info=None, memberships=None):
        event = {
            "schema": RESIDENT_CONVERSATION_SCHEMA,
            "event_type": event_type,
            "resident_id": resident_id,
            "cursor": cursor,
            "occurred_at": occurred_at,
            "payload": copy.deepcopy(dict(payload)),
        }
        from ..family import maintenance_store
        if event_type == INPUT_STATE_CHANGED and subject_id:
            value = payload["input_state"]
            if "work" not in value:
                if not held_info:
                    maintenance_store.observe(connection, resident_id, subject_id, value["state"], cursor,
                                              memberships=memberships)
                input_state_changed_in(connection, resident_id, subject_id, value["state"], value["updated_at"],
                                       held_info=held_info)
        elif event_type == QUEUE_CHANGED:
            maintenance_store.observe_queue(connection, resident_id, payload["queue"]["items"])
        from . import unread as resident_unread
        resident_unread.project_event(self.repository, connection, event, settling=settling, message=message)
        return event

    @staticmethod
    def record_work_changes(connection, resident_id: str, changes: Sequence[dict[str, Any]]) -> None:
        """Append one ordered batch under the Conversation lock.

        These are Execution facts only. Repeating the delivery state in the
        event must not re-run delivery alerts, Family duties or path steps.
        """
        if not changes:
            return
        result = connection.execute("""
            WITH active AS (
                SELECT resident_id FROM residents WHERE resident_id=%s FOR SHARE
            ), advanced AS (
                UPDATE conversation_states s SET cursor=s.cursor+%s
                FROM active WHERE s.resident_id=active.resident_id
                RETURNING s.resident_id, s.cursor-%s AS base
            )
            INSERT INTO conversation_events(resident_id, cursor, event_type, subject_id, occurred_at, payload_json)
            SELECT resident_id, base+ordinal, %s, value->>'message_id', %s,
                   jsonb_build_object('input_state', value)
            FROM advanced CROSS JOIN jsonb_array_elements(%s::jsonb) WITH ORDINALITY AS item(value, ordinal)
            ORDER BY ordinal
        """, (resident_id, len(changes), len(changes), INPUT_STATE_CHANGED, utc_now(), compact_json(changes)))
        if result.rowcount != len(changes):
            raise KeyError(resident_id)

    def execution_settings_changed(
        self,
        resident_id: object,
        settings: Mapping[str, Any], *, previous=None, backend=None,
    ) -> dict[str, Any] | None:
        """Publish a change receipt; current settings remain owned by Residents."""
        stream_id = required_resident_id(resident_id)

        def write(connection: Any) -> dict[str, Any]:
            payload = {"runtime_settings": dict(settings)}
            stored = dict(payload)
            if previous and backend and backend != "provider_api":
                from .model_history import options
                old = options(previous)
                if old["model"] and old != options(settings):
                    stored["previous_model_options"] = {**old, "backend": backend}
            return self.record_event(
                connection, stream_id, RUNTIME_SETTINGS_CHANGED, payload, stored_payload=stored,
            )

        with self.protocol_scope(stream_id, transactional=True):
            return self.state_store.database.write(write)

    def context_reset_boundary(self, resident_id: object) -> list[str]:
        return self.agent_data.displayed_chat_message_ids(required_resident_id(resident_id))

    def archive_context(
        self, resident_id: object, *, archived_at: str = "",
        message_ids: Sequence[str] | None = None,
    ) -> list[str]:
        """Tell the Conversation that a clear ended these messages' place in the Chat.

        The clear itself is the context reset mark in the trace
        (``AgentDataStore.record_context_reset``): the Chat is what comes
        after the last one.  Announcing the same clear again sends the same
        events once more, which readers apply idempotently.
        """

        stream_id = required_resident_id(resident_id)
        del archived_at
        selected_ids = (
            [str(value) for value in message_ids]
            if message_ids is not None
            else self.context_reset_boundary(stream_id)
        )
        def write(connection: Any) -> None:
            for message_id in selected_ids:
                self.record_event(
                    connection,
                    stream_id,
                    MESSAGE_UPDATED,
                    {"message_id": message_id, "removed": True},
                    subject_id=message_id,
                )
            # The lifecycle owner has recorded the reset boundary before this
            # projection. Announce it even when there are no displayed messages:
            # a Fork's inheritance card still needs the completed clear fact.
            self.record_event(
                connection, stream_id, CONTEXT_CLEARED, {"context_cleared": True},
            )
        with self.protocol_scope(stream_id, transactional=True):
            self.state_store.database.write(write)
        return selected_ids

    def retire_missing_arrival(self, resident_id: str, occurrence_message_id: str, cursor: int | None,
                              *, payload_message_id: str) -> tuple[dict | None, bool]:
        """Retire the source occurrence after rechecking its payload under the admission lock."""
        with self.protocol_scope(resident_id, transactional=True), self.state_store.database.transaction() as connection:
            recovered = self.repository.message(resident_id, payload_message_id)
            if recovered is not None:
                return recovered, False
            retired = connection.execute("""
                UPDATE conversation_events SET routing_obsolete=TRUE
                WHERE resident_id=%s AND subject_id=%s
                  AND (%s::bigint IS NULL OR cursor=%s)
                  AND payload_json #>> '{input_state,state}' IN ('queued','running')
                  AND event_type=%s AND NOT routing_obsolete
            """, (resident_id, occurrence_message_id, cursor, cursor, INPUT_STATE_CHANGED))
            return None, bool(retired.rowcount)

    def events_after(
        self,
        resident_id: object,
        after_cursor: object,
        *,
        limit: int = 500,
        arrivals_only: bool = False,
    ) -> dict[str, Any]:
        stream_id = required_resident_id(resident_id)
        cursor = max(0, int(after_cursor or 0))
        safe_limit = max(1, min(int(limit or 500), 2000))
        with self.state_store.database.read() as connection:
            state = connection.execute(
                'SELECT cursor FROM conversation_states WHERE resident_id = %s',
                (stream_id,),
            ).fetchone()
            if state is None:
                resident = connection.execute(
                    'SELECT 1 FROM residents WHERE resident_id = %s',
                    (stream_id,),
                ).fetchone()
                if resident is None:
                    raise KeyError(stream_id)
                # A registered, unused Resident has an empty stream. Reads must
                # not create runtime state just to let its first watcher attach.
                return {
                    "resident_id": stream_id,
                    "after_cursor": cursor,
                    "cursor": 0,
                    "events": [],
                }
            predicate = " AND event_type=%s AND NOT routing_obsolete" if arrivals_only else ""
            params = (stream_id, cursor, INPUT_STATE_CHANGED, safe_limit) if arrivals_only else (stream_id, cursor, safe_limit)
            rows = connection.execute(
                "SELECT cursor, event_type, occurred_at, payload_json FROM conversation_events "
                "WHERE resident_id=%s AND cursor>%s" + predicate + " ORDER BY cursor LIMIT %s", params,
            ).fetchall()
        events = [
            {
                "schema": RESIDENT_CONVERSATION_SCHEMA,
                "event_type": str(row["event_type"]),
                "resident_id": stream_id,
                "cursor": int(row["cursor"]),
                "occurred_at": iso_time(row["occurred_at"]),
                "payload": located_record(row["payload_json"]),
            }
            for row in rows
        ]
        if not arrivals_only:
            events = self.hydrate_events(events)
        return {
            "resident_id": stream_id,
            "after_cursor": cursor,
            "cursor": int(state["cursor"] or 0),
            "events": events,
        }

    def hydrate_events(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Fill events read from the log with what the trace holds now.

        A message event carries the message (the log keeps only its header);
        a finished input's state carries its final reply.  A message the trace
        no longer has leaves its event without payload, for the reader to
        take a Snapshot instead.
        """


        from . import queue_history

        queue_history.expand(self.state_store.database, events)
        wanted: dict[str, tuple[set[str], set[str]]] = {}
        for event in events:
            payload = event.get("payload") or {}
            if event["event_type"] == RUNTIME_SETTINGS_CHANGED:
                payload.pop("previous_model_options", None)
            messages, inputs = wanted.setdefault(str(event["resident_id"]), (set(), set()))
            if event["event_type"] in {MESSAGE_APPENDED, MESSAGE_UPDATED} and isinstance(payload.get("message"), Mapping):
                messages.add(str(payload["message"].get("message_id") or ""))
            elif event["event_type"] == INPUT_STATE_CHANGED and isinstance(payload.get("input_state"), Mapping):
                if payload["input_state"].get("state") in TERMINAL_INPUT_STATES:
                    inputs.add(str(payload["input_state"].get("message_id") or ""))
        finished = {resident_id: sorted(inputs) for resident_id, (_, inputs) in wanted.items() if inputs}
        finals = self.agent_data.chat_final_replies_many(finished) if finished else {}
        # Relay pages can contain multiple Residents and a Fork can share
        # message IDs with its source. Always key occurrences by both IDs.
        requested = [(resident_id, message_id) for resident_id, (ids, _) in wanted.items()
                     for message_id in sorted(ids)]
        stored = self.agent_data.trace_chat_messages_many(requested) if requested else {}
        found: dict[str, tuple[dict[str, dict[str, Any]], dict[str, tuple[str, str]]]] = {}
        for resident_id, (message_ids, _) in wanted.items():
            messages = {mid: message_from_storage(stored[resident_id, mid])
                        for mid in sorted(message_ids) if (resident_id, mid) in stored}
            self.repository.messages.project_question_closures(resident_id, messages.values())
            resident_domain_port.project_messages(resident_id, list(messages.values()), repository=self.repository)
            found[resident_id] = (messages, finals.get(resident_id, {}))
        for event in events:
            payload = event.get("payload") or {}
            messages, replies = found.get(str(event["resident_id"]), ({}, {}))
            if event["event_type"] in {MESSAGE_APPENDED, MESSAGE_UPDATED} and isinstance(payload.get("message"), Mapping):
                stored = messages.get(str(payload["message"].get("message_id") or ""))
                if stored is None:
                    event.pop("payload", None)
                    event["payload_omitted"] = True
                else:
                    event["payload"] = {**payload, "message": copy.deepcopy(stored)}
            elif event["event_type"] == INPUT_STATE_CHANGED and isinstance(payload.get("input_state"), Mapping):
                state = dict(payload["input_state"])
                state["reply_message_ids"] = final_reply(state.get("state"), replies.get(str(state.get("message_id") or "")))
                event["payload"] = {**payload, "input_state": state}
        return events
