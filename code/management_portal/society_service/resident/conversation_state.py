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

        stream_id = required_resident_id(resident_id)
        queue = self.queues([stream_id])[stream_id]

        def write(connection: Any) -> dict[str, Any] | None:
            self.events.ensure_conversation(connection, stream_id)
            if self.events.told_queue(connection, stream_id) == queue:
                return None
            return self.events.record_event(connection, stream_id, QUEUE_CHANGED, {"queue": queue})

        with self.events.protocol_scope(stream_id, transactional=True):
            with self.state_store.database.read_current() as connection:
                if self.events.told_queue(connection, stream_id) == queue:
                    return None
            return self.state_store.database.write(write)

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

        selected = list(dict.fromkeys(
            required_resident_id(resident_id)
            for resident_id in resident_ids
        ))
        if not selected:
            return {}
        rows: dict[str, Any] = {}
        existing: set[str] = set()
        with self.state_store.database.read() as connection:
            for offset in range(0, len(selected), 500):
                batch = selected[offset:offset + 500]
                for row in connection.execute(
                    PROJECTION, (batch, batch),
                ).fetchall():
                    rows[str(row["resident_id"])] = row
                existing.update(
                    str(row["resident_id"])
                    for row in connection.execute(
                        "SELECT resident_id FROM residents WHERE resident_id = ANY(%s)",
                        (batch,),
                    ).fetchall()
                )
        queues = self.queues([resident_id for resident_id in selected if resident_id in existing])
        return {
            resident_id: self._current_projection_from_row(resident_id, rows.get(resident_id), queues[resident_id])
            for resident_id in queues
        }

    def runboard_activity(self, resident_ids):
        """Read the published work state and waiting IDs without opening any message."""
        selected = list(dict.fromkeys(required_resident_id(item) for item in resident_ids))
        if not selected:
            return {}
        with self.state_store.database.read() as connection:
            rows = connection.execute(
                "SELECT c.resident_id, c.state_json, m.message_id FROM conversation_states c "
                "JOIN residents r USING (resident_id) "
                "LEFT JOIN resident_mailbox m ON m.resident_id=c.resident_id AND m.place='queue' "
                "WHERE c.resident_id=ANY(%s) ORDER BY c.resident_id,m.position",
                (selected,),
            ).fetchall()
        activities = {}
        for row in rows:
            rid = row["resident_id"]
            if rid not in activities:
                state = normalized_state(row["state_json"] or {}, strict=False)
                activities[rid] = {"status": state["work_state"], "work_phase": state.get("work_phase", ""),
                                   "message_id": state["active_message_id"], "queued_messages": []}
            activity = activities[rid]
            if row["message_id"] and activity["status"] in {"queued", "running", "stopping"}:
                activity["queued_messages"].append({"message_id": row["message_id"]})
        return activities

    def states(self, resident_ids):
        """Derive work from the active turn/queue and intake from the Resident."""
        from . import execution_storage as resident_execution_storage
        from ..domain_ports import execution_port
        selected = list(dict.fromkeys(required_resident_id(item) for item in resident_ids))
        if not selected:
            return {}
        with self.state_store.database.read_transaction() as connection:
            rows = connection.execute('SELECT resident_id,intake_open FROM residents WHERE resident_id=ANY(%s)',(selected,)).fetchall()
            turns = resident_execution_storage.read(connection, selected, content=False)
            queued = {}
            for row in connection.execute(
                "SELECT resident_id,message_id FROM resident_mailbox WHERE resident_id=ANY(%s) AND place='queue' ORDER BY resident_id,position", (selected,),
            ).fetchall():
                queued.setdefault(row['resident_id'], []).append({'user_message_id': row['message_id']})
        requested = {job['execution_id']: job['actor'] for _revision,job in turns.values() if resident_domain_port.submitted_execution_id(job) and job.get('actor') and resident_domain_port.is_active(job) and not resident_domain_port.completion_applied(job) and not job.get('stop_requested_at') and not (job.get('finalization_retry') or {}).get('opened_at')}
        snapshots = {}
        entries = list(requested.items())
        for offset in range(0,len(entries),500):
            snapshots.update(execution_port.service().states(dict(entries[offset:offset+500])))
        result = {}
        for row in rows:
            resident_id = row['resident_id']
            job = turns.get(resident_id,(0,{}))[1]
            job['queue'] = queued.get(resident_id,[])
            intake = 'closed' if row['intake_open'] is False else 'open'
            job['intake_state'] = intake
            result[resident_id] = resident_domain_port.conversation_state(job,intake_state=intake,snapshot=snapshots.get(job.get('execution_id'),{}))
        return result

    def state_snapshots(
        self,
        resident_ids: Iterable[object],
    ) -> dict[str, dict[str, Any]]:
        selected = list(dict.fromkeys(
            required_resident_id(resident_id)
            for resident_id in resident_ids
        ))
        if not selected:
            return {}
        rows: dict[str, Any] = {}
        latest_input_states: dict[str, dict[str, Any]] = {}
        input_kinds = sorted(INPUT_STATES)
        with self.state_store.database.read() as connection:
            for offset in range(0, len(selected), 500):
                batch = selected[offset:offset + 500]
                placeholders = ",".join("%s" for _ in batch)
                for row in connection.execute(
                    "SELECT resident_id, cursor FROM conversation_states "
                    f"WHERE resident_id IN ({placeholders})",
                    batch,
                ).fetchall():
                    rows[str(row["resident_id"])] = row
                for input_row in connection.execute(
                    # The (resident, state, updated_at) index yields at most
                    # one candidate per state. LATERAL runs that lookup once
                    # per (resident, state) pair; a correlated subquery joined
                    # back to the table can be re-evaluated for every history
                    # row when the planner has no statistics yet.
                    "WITH requested(resident_id) AS (VALUES "
                    + ",".join('(%s)' for _ in batch)
                    + "), kinds(state) AS (VALUES "
                    + ",".join('(%s)' for _ in input_kinds)
                    + ") SELECT latest.resident_id, latest.message_id, latest.state, latest.updated_at "
                    "FROM requested CROSS JOIN kinds CROSS JOIN LATERAL ("
                    "SELECT candidate.resident_id, candidate.message_id, candidate.state, candidate.updated_at "
                    "FROM conversation_input_states AS candidate "
                    "WHERE candidate.resident_id = requested.resident_id "
                    "AND candidate.state = kinds.state "
                    "ORDER BY candidate.updated_at DESC, candidate.message_id DESC LIMIT 1"
                    ") AS latest",
                    [*batch, *input_kinds],
                ).fetchall():
                    resident_id = str(input_row["resident_id"])
                    value = {
                        "message_id": str(input_row["message_id"]),
                        "state": str(input_row["state"]),
                        "updated_at": iso_time(input_row["updated_at"]),
                    }
                    current = latest_input_states.get(resident_id)
                    if current is None or (
                        value["updated_at"], value["message_id"]
                    ) > (current["updated_at"], current["message_id"]):
                        latest_input_states[resident_id] = value
        live_states = self.states(selected)
        return {
            resident_id: {
                "resident_id": resident_id,
                "state": (
                    live_states[resident_id]
                ),
                "cursor": (
                    int(rows[resident_id]["cursor"] or 0)
                    if resident_id in rows
                    else 0
                ),
                "latest_input_state": dict(
                    latest_input_states.get(resident_id) or {}
                ),
            }
            for resident_id in selected
            if resident_id in live_states
        }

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
    ) -> dict[str, Any]:
        queue = self.queues([resident_id])[resident_id]
        with self.state_store.database.read() as connection:
            row = self._retained_projection_row(connection, resident_id)
            if row is None:
                return {
                    "state": default_state(),
                    "input_states": [],
                    "activities": [],
                    "queue": queue,
                    "runtime_settings": runtime_settings(row),
                    "cursor": 0,
                }
            return {
                "input_states": self.inputs.input_states_for_snapshot(
                    connection,
                    resident_id,
                    visible_message_input_ids(messages),
                ),
                "state": normalized_state(
                    located_record(row["state_json"]) or default_state(),
                    strict=False,
                ),
                "activities": protocol_activities(
                    resident_id,
                    located_record(row["activity_json"]),
                ),
                "queue": queue,
                "runtime_settings": runtime_settings(row),
                "cursor": int(row["cursor"] or 0),
            }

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
            projection = self._snapshot_projection(stream_id, messages)
            if projection["cursor"] == before_cursor or attempt:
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
