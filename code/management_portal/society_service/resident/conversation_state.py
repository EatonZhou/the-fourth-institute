"""Each Resident's current work state, activities and queue, and the snapshots that show them with recent messages."""
from __future__ import annotations

from ..domain_ports import resident_domain_port
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from management_common.async_questions import visible_message_input_ids
from management_common.database.time import iso_time
from management_common.location_records import located_record
from management_common.state import deletions


from .conversation_events import ConversationEvents
from .conversation_settings import PROJECTION, runtime_settings
from .conversation_inputs import ConversationInputs
from .conversation_messages import ConversationMessages
from .conversation_records import ACTIVITY_CHANGED, DEFAULT_HISTORY_LIMIT, INPUT_STATES, LIVE_CHANNEL, LIVE_EVENT_TYPES, MAX_HISTORY_LIMIT, QUEUE_CHANGED, RESIDENT_CONVERSATION_SCHEMA, STATE_CHANGED, compact_json, default_state, live_activity_event, message_from_storage, normalized_state, protocol_activities, protocol_queue, required_resident_id
from ..state_store import LineageDataStore

if TYPE_CHECKING:
    from .conversation_stream import ResidentConversationRepository


# Both reads join the live Resident as r. Groups contribute only their queue head.
_QUEUE_IDS = """ARRAY(SELECT m.message_id FROM resident_mailbox m
                      WHERE m.resident_id = r.resident_id AND m.place = 'queue'
                      ORDER BY m.position) AS queued_ids"""


class ConversationProjection:
    """Each Resident's current work state, activities and queue, and the snapshots that show them with recent messages."""

    def __init__(
        self,
        state_store: LineageDataStore,
        agent_data,
        events: ConversationEvents,
        messages: ConversationMessages,
        inputs: ConversationInputs,
        repository: "ResidentConversationRepository",
    ) -> None:
        self.state_store = state_store
        self.agent_data = agent_data
        self.events = events
        self.messages = messages
        self.inputs = inputs
        self.repository = repository

    def _set_projection(
        self,
        resident_id: object,
        *,
        column: str,
        value: object,
        event_type: str,
        payload_key: str,
    ) -> dict[str, Any] | None:
        stream_id = required_resident_id(resident_id)
        # Capture the provenance on this event. Later opens or closes must not
        # change the explanation when a client replays the original cursor.
        closed_state = event_type == STATE_CHANGED and value.get("intake_state") == "closed"
        resident_join = "JOIN residents r USING (resident_id)" if closed_state else ""
        intake_columns = ", r.intake_open, r.intake_transition_id" if closed_state else ""

        def event_value(row):
            if closed_state and row is not None and row["intake_open"] is False:
                from .intake_reason import close_reason
                return {**value, "execution_gate": {
                    "state": "closed", "reason": close_reason(row["intake_transition_id"]),
                }}
            return value

        def write(connection: Any) -> dict[str, Any] | None:
            self.events.ensure_conversation(connection, stream_id)
            row = connection.execute(
                f"SELECT c.cursor, c.{column}{intake_columns} FROM conversation_states c "
                f"{resident_join} WHERE c.resident_id = %s",
                (stream_id,),
            ).fetchone()
            stored = event_value(row)
            if row is not None and located_record(row[column]) == stored:
                return None
            if event_type in LIVE_EVENT_TYPES:
                connection.execute(
                    f"UPDATE conversation_states SET {column} = %s WHERE resident_id = %s",
                    (compact_json(stored), stream_id),
                )
                # Delivered on commit to every instance's event relay.
                connection.execute(
                    "SELECT pg_notify(%s, current_schema() || ':' || %s)",
                    (LIVE_CHANNEL, stream_id),
                )
                return live_activity_event(stream_id, int(row["cursor"] or 0), value)
            advanced = connection.execute(
                f"UPDATE conversation_states SET {column}=%s, cursor=cursor+1 "
                "WHERE resident_id=%s RETURNING cursor",
                (compact_json(stored), stream_id),
            ).fetchone()
            return self.events.append_at_cursor(
                connection, stream_id, advanced["cursor"], event_type, {payload_key: stored},
            )

        with self.events.protocol_scope(stream_id, transactional=True):
            # Replayed runtime projections must not queue behind the shared
            # writer while holding this Resident's cancellation/state lock.
            # A changed/missing row still uses the authoritative write check.
            with self.state_store.database.read_current() as connection:
                row = connection.execute(
                    f"SELECT c.{column}{intake_columns} FROM residents AS r "
                    "LEFT JOIN conversation_states AS c ON c.resident_id = r.resident_id "
                    "WHERE r.resident_id = %s",
                    (stream_id,),
                ).fetchone()
                if row is None:
                    raise KeyError(stream_id)
                if located_record(row[column]) == event_value(row):
                    return None
            event = self.state_store.database.write(write)
        return event

    def set_state(self, resident_id: object, state: Mapping[str, Any]) -> dict[str, Any] | None:
        return self._set_projection(
            resident_id,
            column="state_json",
            value=normalized_state(state, strict=True),
            event_type=STATE_CHANGED,
            payload_key="state",
        )

    def set_activities(self, resident_id: object, activities: object) -> dict[str, Any] | None:
        stream_id = required_resident_id(resident_id)
        return self._set_projection(
            stream_id,
            column="activity_json",
            value=protocol_activities(stream_id, activities),
            event_type=ACTIVITY_CHANGED,
            payload_key="activities",
        )

    def queues(self, resident_ids: Iterable[object]) -> dict[str, dict[str, Any]]:
        """Each Resident's waiting queue, read from its Mailbox (decision_15f7df737ed5).

        Nothing keeps a copy of it: the queue is the Mailbox's queue rows, behind
        a Job head that is held.
        """


        selected = list(dict.fromkeys(required_resident_id(item) for item in resident_ids))
        jobs = self.state_store.resident_execution_records(selected)
        return {
            resident_id: protocol_queue(resident_id, resident_domain_port.public_queue(self.repository, resident_id, jobs.get(resident_id) or {}))
            for resident_id in selected
        }

    def publish_queue(self, resident_id: object) -> dict[str, Any] | None:
        """Record a queue event when the Mailbox's queue is not the one watchers were told."""

        from . import queue_history

        stream_id = required_resident_id(resident_id)
        # Trace fallback for a held input can require Execution. Finish it
        # before taking the conversation lock, then fence stale renderings.
        observed = self.state_store.resident_execution_record_with_revision(stream_id)
        queue = protocol_queue(stream_id, resident_domain_port.public_queue(
            self.repository, stream_id, observed["state"],
        ))
        with self.events.protocol_scope(stream_id, transactional=True):
            with self.state_store.database.transaction() as connection:
                encoded = queue_history.encode(connection, queue, observed["revision"])
                if encoded is None:
                    return None
                return self.events.record_event(
                    connection, stream_id, QUEUE_CHANGED, {"queue": queue}, stored_payload=encoded,
                )

    def _current_projection_from_row(
        self,
        resident_id: str,
        row: Any | None,
        queue: Mapping[str, Any],
    ) -> dict[str, Any]:
        if row is None:
            return {
                "resident_id": resident_id,
                "state": default_state(),
                "activities": [],
                "queue": dict(queue),
                "runtime_settings": runtime_settings(row),
                "cursor": 0,
            }
        return {
            "resident_id": resident_id,
            "state": normalized_state(
                located_record(row["state_json"]) or default_state(),
                strict=False,
            ),
            "activities": protocol_activities(
                resident_id,
                located_record(row["activity_json"]),
            ),
            "queue": dict(queue),
            "runtime_settings": runtime_settings(row),
            "cursor": int(row["cursor"] or 0),
        }

    @staticmethod
    def _retained_projection_row(connection, resident_id):
        row = connection.execute(PROJECTION, ([resident_id], [resident_id])).fetchone()
        # PROJECTION also selects live identities without conversation state.
        # An absent row can still belong to a retained, deleted identity.
        if row is None and deletions.get(connection, "resident", resident_id) is None:
            raise KeyError(resident_id)
        return row

    def current_projection(self, resident_id: object) -> dict[str, Any]:
        stream_id = required_resident_id(resident_id)
        with self.state_store.database.read() as connection:
            row = self._retained_projection_row(connection, stream_id)
        return self._current_projection_from_row(stream_id, row, self.queues([stream_id])[stream_id])

    def activities(self, resident_id: object) -> list[dict[str, Any]]:
        """Read only the transient Activity projection, as the snapshot shows it."""

        stream_id = required_resident_id(resident_id)
        with self.state_store.database.read() as connection:
            row = connection.execute(
                'SELECT activity_json FROM conversation_states WHERE resident_id = %s',
                (stream_id,),
            ).fetchone()
        if row is None:
            return []
        return protocol_activities(stream_id, located_record(row["activity_json"]))

    def published_state(self, resident_id):
        """Last UI notification, used only to avoid re-publishing its content."""
        with self.state_store.database.read() as connection:
            row = connection.execute('SELECT state_json FROM conversation_states WHERE resident_id=%s', (required_resident_id(resident_id),)).fetchone()
        return normalized_state(located_record(row['state_json']), strict=False) if row else default_state()

    def current_state(self, resident_id):
        stream_id = required_resident_id(resident_id)
        values = self.states([stream_id])
        if stream_id not in values:
            raise KeyError(stream_id)
        return values[stream_id]

    def current_projections(
        self,
        resident_ids: Iterable[object],
    ) -> dict[str, dict[str, Any]]:
        """Read complete current projections for multiple Residents atomically."""

        selected = list(dict.fromkeys(required_resident_id(item) for item in resident_ids))
        if not selected:
            return {}
        rows = {}
        with self.state_store.database.read() as connection:
            for offset in range(0, len(selected), 500):
                batch = selected[offset:offset + 500]
                # Retained conversations are readable individually, but the
                # batch contains only live identities from this same join.
                for row in connection.execute(PROJECTION, (batch, batch)).fetchall():
                    if row["live"]:
                        rows[row["resident_id"]] = row
        queues = self.queues([rid for rid in selected if rid in rows])
        return {rid: self._current_projection_from_row(rid, rows[rid], queue)
                for rid, queue in queues.items()}

    def runboard_activity(self, resident_ids):
        """Read the published work state and waiting IDs without opening any message."""
        selected = list(dict.fromkeys(required_resident_id(item) for item in resident_ids))
        if not selected:
            return {}
        with self.state_store.database.read() as connection:
            rows = connection.execute(
                f"SELECT c.resident_id, c.state_json, {_QUEUE_IDS} FROM conversation_states c "
                "JOIN residents r USING (resident_id) "
                "WHERE c.resident_id=ANY(%s) ORDER BY c.resident_id",
                (selected,),
            ).fetchall()
        activities = {}
        for row in rows:
            state = normalized_state(row["state_json"] or {}, strict=False)
            waiting = row["queued_ids"] if state["work_state"] in {"queued", "running", "stopping"} else ()
            activities[row["resident_id"]] = {
                "status": state["work_state"], "work_phase": state.get("work_phase", ""),
                "message_id": state["active_message_id"],
                "queued_messages": [{"message_id": mid} for mid in waiting if mid],
            }
        return activities

    def states(self, resident_ids):
        """Derive work from the active turn/queue and intake from the Resident."""
        return self._states(resident_ids, include_snapshot=False)

    def state_snapshots(
        self,
        resident_ids: Iterable[object],
    ) -> dict[str, dict[str, Any]]:
        return self._states(resident_ids, include_snapshot=True)

    @staticmethod
    def _state_rows(connection, selected, *, include_snapshot):
        # The queue IDs retain ordering and validation against the turn and
        # Send now inputs. Neither the preparation nor the messages are needed.
        columns = joins = ""
        params = [selected]
        if include_snapshot:
            columns = ", c.cursor, latest.message_id, latest.state, latest.updated_at"
            params.insert(0, sorted(INPUT_STATES))
            # Probe the input index once per kind, only for existing conversations.
            joins = """
            LEFT JOIN conversation_states AS c USING (resident_id)
            LEFT JOIN LATERAL (
                SELECT candidate.*
                FROM unnest(%s::text[]) AS kinds(state)
                CROSS JOIN LATERAL (
                    SELECT i.message_id, i.state, i.updated_at
                    FROM conversation_input_states AS i
                    WHERE i.resident_id = c.resident_id AND i.state = kinds.state
                    ORDER BY i.updated_at DESC, i.message_id DESC LIMIT 1
                ) AS candidate
                ORDER BY candidate.updated_at DESC, candidate.message_id COLLATE "C" DESC LIMIT 1
            ) AS latest ON true
            """
        return connection.execute(
            f"""
            SELECT r.resident_id, r.intake_open, t.execution_id, t.input_message_id,
                   t.event_cursor, t.progress_json, {_QUEUE_IDS}{columns}
            FROM residents r
            LEFT JOIN resident_execution_work t USING (resident_id)
            {joins}
            WHERE r.resident_id = ANY(%s)
            """, params,
        ).fetchall()

    def _states(self, resident_ids: Iterable[object], *, include_snapshot: bool) -> dict[str, dict[str, Any]]:
        from ..domain_ports import execution_port

        return self.read_states(self.state_store, resident_ids, include_snapshot=include_snapshot,
                                work=resident_domain_port, execution=execution_port)

    @classmethod
    def read_states(cls, state_store, resident_ids: Iterable[object], *, include_snapshot: bool,
                    work, execution) -> dict[str, dict[str, Any]]:
        """Read turns once, then fetch execution states outside the database read."""
        from . import execution_storage as resident_execution_storage

        selected = list(dict.fromkeys(required_resident_id(item) for item in resident_ids))
        if not selected:
            return {}
        with state_store.database.read() as connection:
            rows = cls._state_rows(connection, selected, include_snapshot=include_snapshot)
        turns = {row["resident_id"]: resident_execution_storage.unpack(row, content=False)
                 for row in rows if row["execution_id"] is not None}
        requested = {
            job["execution_id"]: job["actor"]
            for job in turns.values()
            if work.submitted_execution_id(job) and job.get("actor")
            and work.is_active(job) and not work.completion_applied(job)
            and not job.get("stop_requested_at") and not (job.get("finalization_retry") or {}).get("opened_at")
        }
        snapshots = {}
        entries = list(requested.items())
        for offset in range(0, len(entries), 500):
            snapshots.update(execution.service().states(dict(entries[offset:offset + 500])))

        by_id = {row["resident_id"]: row for row in rows}
        result = {}
        for resident_id in selected:
            row = by_id.get(resident_id)
            if row is None:
                continue
            job = turns.get(resident_id, {})
            job["queue"] = [{"user_message_id": mid} for mid in row["queued_ids"]]
            intake = "closed" if row["intake_open"] is False else "open"
            job["intake_state"] = intake
            state = work.conversation_state(
                job, intake_state=intake, snapshot=snapshots.get(job.get("execution_id"), {}),
            )
            if not include_snapshot:
                result[resident_id] = state
                continue
            result[resident_id] = {
                "resident_id": resident_id,
                "state": state,
                "cursor": int(row["cursor"] or 0),
                "latest_input_state": {
                    "message_id": row["message_id"],
                    "state": row["state"],
                    "updated_at": iso_time(row["updated_at"]),
                } if row["message_id"] is not None else {},
            }
        return result

    def cursors(self, resident_ids: Iterable[object]) -> dict[str, int]:
        selected = [required_resident_id(value) for value in resident_ids]
        if not selected:
            return {}
        with self.state_store.database.read() as connection:
            rows = connection.execute(
                "SELECT resident_id, cursor FROM conversation_states WHERE resident_id = ANY(%s)",
                (selected,),
            ).fetchall()
        return {row["resident_id"]: int(row["cursor"] or 0) for row in rows}

    def _snapshot_projection(
        self,
        resident_id: str,
        messages: list[dict[str, Any]],
        retry_on_change_from: int | None,
    ) -> dict[str, Any] | None:
        queue = self.queues([resident_id])[resident_id]
        with self.state_store.database.read() as connection:
            row = self._retained_projection_row(connection, resident_id)
            # A discarded page needs neither the visible input states nor
            # the execution and final reply lookups for every completed turn.
            cursor = int(row["cursor"] or 0) if row is not None else 0
            if retry_on_change_from is not None and cursor != retry_on_change_from:
                return None
            inputs = self.inputs.snapshot_input_values(
                connection, resident_id, visible_message_input_ids(messages),
            ) if row is not None else []
        # Return the SQL connection before asking Execution for trace facts.
        projection = self._current_projection_from_row(resident_id, row, queue)
        projection["input_states"] = self.inputs.with_replies(resident_id, inputs)
        return projection

    def snapshot(
        self,
        resident_id: object,
        *,
        history_limit: int = DEFAULT_HISTORY_LIMIT,
    ) -> dict[str, Any]:
        stream_id = required_resident_id(resident_id)
        limit = max(1, min(int(history_limit or DEFAULT_HISTORY_LIMIT), MAX_HISTORY_LIMIT))
        # A page snapshot is a read projection, not a writer command. Read the
        # two stores without the Conversation or Resident locks and retry once
        # when the durable event cursor changes while the page is assembled.
        # Keep the cursor captured BEFORE the message page. On a busy second
        # attempt, the projection may include commits absent from that page;
        # claiming its later cursor would make those messages unrecoverable.
        for attempt in range(2):
            before_cursor = self.cursors([stream_id]).get(stream_id, 0)
            page = self.agent_data.read_chat_message_page(
                stream_id,
                limit=limit,
            )
            selected = page.get("messages") or []
            messages = self.messages.tool_status_messages(
                [message_from_storage(item) for item in selected],
                resident_id=stream_id,
            )
            projection = self._snapshot_projection(stream_id, messages, None if attempt else before_cursor)
            if projection is not None:
                break
        return {
            "schema": RESIDENT_CONVERSATION_SCHEMA,
            "resident_id": stream_id,
            "messages": messages,
            "state": projection["state"],
            "input_states": projection["input_states"],
            "activities": projection["activities"],
            "queue": projection["queue"],
            "runtime_settings": projection["runtime_settings"],
            "cursor": before_cursor,
            "next_page_token": (
                str(page.get("next_before_ordinal"))
                if page.get("next_before_ordinal")
                else ""
            ),
        }
