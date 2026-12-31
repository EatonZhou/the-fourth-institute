"""The state of each input in a Resident Conversation, its replies and question sets."""
from __future__ import annotations

import copy
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from itertools import groupby
from typing import Any

from management_common.async_questions import question_set
from management_portal.execution import transaction_facts
from management_common.database.time import iso_time, instant

from management_common.clock import utc_now_iso_millis as utc_now

from . import unread
from .conversation_events import ConversationEvents
from .conversation_messages import ConversationMessages
from .conversation_records import outcome_order
from .conversation_records import INPUT_STATES, INPUT_STATE_CHANGED, MESSAGE_UPDATED, TERMINAL_INPUT_STATES, compact_json, final_reply, input_state_value, message_from_storage, message_header, required_resident_id
from ..state_store import LineageDataStore


class ConversationInputs:
    """Where each input stands, its final replies and the question sets that wait for an answer."""

    def __init__(
        self,
        state_store: LineageDataStore,
        agent_data,
        events: ConversationEvents,
        messages: ConversationMessages,
    ) -> None:
        self.state_store = state_store
        self.agent_data = agent_data
        self.events = events
        self.messages = messages
        self._question_slots = OrderedDict()
        from management_common.state.notifications import GenerationCache
        self.status_cache = GenerationCache(max_entries=128)
        self._slot_lock = threading.Lock()

    def completed_input_cursor(self, resident_id: str, message_id: str) -> int | None:
        """The first durable completion position of this input, independent of clocks."""
        with self.state_store.database.read() as connection:
            row = connection.execute(
                "SELECT cursor FROM conversation_events WHERE resident_id=%s AND subject_id=%s "
                "AND event_type=%s AND payload_json->'input_state'->>'state'='completed' "
                "ORDER BY cursor LIMIT 1", (resident_id, message_id, INPUT_STATE_CHANGED),
            ).fetchone()
        return int(row["cursor"]) if row else None

    def question_set_state(self, resident_id: object, message_id: object) -> str:
        """``answered``, ``closed`` or ``open``: the state of the question set an Agent message asks.

        A set is answered once its answer message exists and stays open until
        then: later messages, a person's included, and later question sets
        leave it answerable.  A person may close it unanswered instead; its
        closure belongs only to the card.  The Chat derives the
        same state.
        """

        key = (required_resident_id(resident_id), str(message_id or '').strip())
        states = self.question_set_states([key])
        if key not in states:
            raise ValueError("该 Resident 中的问题不存在或已不可用")
        return states[key]

    def _answer_slots(self, wanted):
        """Reuse only the immutable answer ID of a still-current question occurrence."""
        chat = self.agent_data
        versions = chat.trace_message_versions(wanted)
        answers = {}
        with self._slot_lock:
            for key, version in versions.items():
                cached = self._question_slots.get(key)
                if cached and cached[0] == version:
                    answers[key] = cached[1]
                    self._question_slots.move_to_end(key)
        missing = versions.keys() - answers.keys()
        if not missing:
            return answers
        decoded = {}
        for key, source in chat.trace_chat_messages_many(list(missing)).items():
            questions = question_set(message_from_storage(source))
            if questions is not None:
                answers[key] = (key[0], questions['answer_message_id'])
                if source.get('segment_id') == versions[key][0]:
                    decoded[key] = answers[key]
        # Only retain facts observed at the same revision on both sides of the read.
        verified = chat.trace_message_versions(list(decoded))
        with self._slot_lock:
            for key, answer in decoded.items():
                if verified.get(key) == versions[key]:
                    self._question_slots[key] = (versions[key], answer)
                    self._question_slots.move_to_end(key)
            while len(self._question_slots) > 4096:
                self._question_slots.popitem(last=False)
        return answers

    def question_set_states(self, requests: Sequence[tuple[str, str]], *, reuse_slots: bool = False,
                            include_withdrawn: bool = False) -> dict[tuple[str, str], str]:
        """Current question states by identity; missing/invalid questions are omitted.

        Read only selected sources and answer slots. Historical trace membership
        survives context reset, just as question_set_state requires.
        """
        wanted = list(dict.fromkeys((required_resident_id(resident), message) for resident, message in requests))
        result = {}
        unanswered = {}
        if reuse_slots:
            answers = self._answer_slots(wanted)
        else:
            answers = {key: (key[0], questions["answer_message_id"])
                       for key, message in self.agent_data.trace_chat_messages_many(wanted).items()
                       if (questions := question_set(message_from_storage(message))) is not None}
        stored = self.messages.stored_message_keys(list(answers.values()))
        for key, answer in answers.items():
            if answer in stored:
                result[key] = 'answered'
            else:
                unanswered[key] = answer
        if unanswered:
            slots = list(unanswered.values())
            with self.state_store.database.read() as connection:
                closed = self.messages.closed_answer_slots(connection, slots)
                withdrawn = set()
                if include_withdrawn:
                    rows = connection.execute(
                        "SELECT resident_id,message_id FROM conversation_input_states "
                        "JOIN unnest(%s::text[],%s::text[]) requested(resident_id,message_id) "
                        "USING(resident_id,message_id) WHERE error_json->>'code'='queue_withdrawn'",
                        ([resident for resident, _ in slots], [message for _, message in slots]),
                    ).fetchall()
                    withdrawn = {(row["resident_id"], row["message_id"]) for row in rows}
            for key, slot in unanswered.items():
                result[key] = "closed" if slot in closed else "withdrawn" if slot in withdrawn else "open"
        return result

    def close_question_set(self, resident_id: object, message_id: object, *, actor: str) -> str:
        """Close an open question set unanswered; nothing is sent to the Resident."""

        stream_id = required_resident_id(resident_id)
        with self.events.protocol_scope(stream_id):
            state = self.question_set_state(stream_id, message_id)
            if state == "answered":
                raise ValueError("这组问题已回答")
            if state == "open":
                message = self.messages.message(stream_id, message_id)
                slot = question_set(message)["answer_message_id"]

                def write(connection):
                    from ..user_pending_question_storage import close_message
                    close_message(connection, stream_id, message["message_id"])
                    self.events.record_event(connection, stream_id, MESSAGE_UPDATED,
                                             {"message": message_header(message), "question_card_closed": True,
                                              "closed_by": str(actor or "")}, subject_id=slot)

                self.state_store.database.write(write)
        return "closed"

    def _record_input_change(self, connection, resident_id: str, value: dict[str, Any], *,
                             settling=None, **metadata) -> None:
        message_id = value["message_id"]
        self.events.record_event(connection, resident_id, INPUT_STATE_CHANGED,
                                 {"input_state": value, **metadata}, subject_id=message_id, settling=settling)
        if value["state"] == "failed":
            from .recovery_tasks import ensure
            ensure(connection, resident_id, message_id)

    def set_input_state(
        self,
        resident_id: object,
        message_id: object,
        state: str,
        *,
        error: Mapping[str, Any] | None = None,
        accepted_members: Sequence[Mapping[str, Any]] | None = None,
        updated_at: str = "",
    ) -> dict[str, Any]:
        """Record where an input stands.  Its replies are not given: they are
        the trace's messages answering it (``reply_to_message_id``)."""

        stream_id = required_resident_id(resident_id)
        target = str(message_id or "").strip()
        clean_state = str(state or "").strip().casefold()
        if not target:
            raise ValueError("Input State requires message_id")
        if clean_state not in INPUT_STATES:
            raise ValueError(f"Unsupported Input State: {clean_state}")

        def prepare_update(current: Any) -> tuple[dict[str, Any], bool]:
            previous = input_state_value(current) if current is not None else None
            existing_error = dict((previous or {}).get("error") or {})
            error_value = dict(error) if error is not None else existing_error
            value = {
                "message_id": target,
                "state": clean_state,
                "updated_at": iso_time(instant(updated_at or utc_now())),
            }
            if error_value:
                value["error"] = error_value
            if previous is not None:
                if (
                    previous["state"] == value["state"]
                    and existing_error == error_value
                    and not updated_at
                ):
                    return previous, False
                if previous == value:
                    return value, False
                if (
                    previous["state"] in TERMINAL_INPUT_STATES
                    and previous["state"] != clean_state
                ):
                    # Execution snapshots and cancellation acknowledgements may
                    # arrive out of order. The first terminal state is durable;
                    # a stale projection must not break later message/activity
                    # events or reopen the input.
                    return previous, False
            return value, True

        def write(connection: Any) -> dict[str, Any]:
            # This callback already runs in the serialized Conversation
            # transaction. Read once, in Resident -> input order, and retain
            # the row while deciding whether the transition is still valid.
            row = connection.execute("""
                WITH active AS (
                    SELECT resident_id FROM residents WHERE resident_id=%s FOR SHARE
                ), current_input AS (
                    SELECT i.* FROM active JOIN conversation_input_states i USING (resident_id)
                    WHERE i.message_id=%s FOR UPDATE OF i
                )
                SELECT i.* FROM active LEFT JOIN current_input i USING (resident_id)
            """, (stream_id, target)).fetchone()
            if row is None:
                raise KeyError(stream_id)
            current = row if row["message_id"] is not None else None
            value, changed = prepare_update(current)
            # Frozen inputs are authoritative once taken out of the Mailbox. Never
            # reattach a split, reassigned, independently queued or settled input.
            if (accepted_members and changed and clean_state in {"running", "completed", "failed", "cancelled"}
                    and value.get("error", {}).get("code") != "mailbox_split"):
                ids = [m["user_message_id"] for m in accepted_members]
                connection.execute("""
                    UPDATE conversation_input_states i SET group_id=%s,group_position=m.pos-1
                    FROM unnest(%s::text[]) WITH ORDINALITY m(id,pos)
                    WHERE i.resident_id=%s AND i.message_id=m.id AND i.message_id<>%s
                      AND i.group_id IS NULL AND i.state IN ('queued','running')
                      AND NOT EXISTS (SELECT FROM resident_mailbox b
                          WHERE b.resident_id=i.resident_id AND b.message_id=i.message_id
                            AND b.group_id IS DISTINCT FROM %s)
                """, (target, ids, stream_id, target, target))
            if not changed:
                return value
            if current is None:
                # Direct transitions can start a stream without an earlier admission.
                connection.execute(
                    "INSERT INTO conversation_states(resident_id) VALUES (%s) ON CONFLICT DO NOTHING",
                    (stream_id,),
                )
            connection.execute(
                'INSERT INTO conversation_input_states(resident_id, message_id, state, error_json, updated_at) '
                'VALUES (%s, %s, %s, %s, %s) ON CONFLICT(resident_id, message_id) DO UPDATE SET '
                'state=excluded.state, error_json=excluded.error_json, updated_at=excluded.updated_at',
                (stream_id, target, clean_state, compact_json(value.get("error", {})), value["updated_at"]),
            )
            terminal = clean_state in TERMINAL_INPUT_STATES
            splitting = value.get("error", {}).get("code") == "mailbox_split"
            members = []
            if clean_state == "running" or (terminal and not splitting):
                member_error = {}
                if clean_state in {"failed", "cancelled"}:
                    member_error = {**value.get("error", {}), "grouped_into_message_id": target}
                members = connection.execute(
                    "UPDATE conversation_input_states SET state=%s,error_json=%s,updated_at=%s "
                    "WHERE resident_id=%s AND group_id=%s AND state IN ('queued','running') "
                    "AND state<>%s RETURNING *",
                    (clean_state, compact_json(member_error), value["updated_at"], stream_id, target, clean_state),
                ).fetchall()
            settling = None
            if terminal:
                from ..domain_ports import resident_domain_port
                resident_domain_port.settle_native_questions(connection, stream_id, input_id=target, cancelled=clean_state == "cancelled")
                # Usage is read from the now-settled Execution. The selected
                # reply may already have streamed before continuation ended;
                # publish its header again so live readers rehydrate the footer.
                member_ids = [row["message_id"] for row in members]
                settling = unread.settlement(self.messages, connection, stream_id, [target, *member_ids], clean_state)
                for reply_id in settling.replies[target]:
                    self.events.record_event(connection, stream_id, MESSAGE_UPDATED,
                                             {"message": {"message_id": reply_id}},
                                             subject_id=reply_id, settling=settling)
            self._record_input_change(connection, stream_id, value, settling=settling)
            if settling is not None:
                # Enrich only the detached command result after event persistence.
                value["reply_message_ids"] = settling.replies[target]
                # An input that ended undelivered (withdrawn, stopped) leaves the Mailbox.
                self.state_store.mailbox_forget(stream_id, [target], places=("pending",), connection=connection)
                # Temporary credentials lent with this message last as long as its input (decision_b820faf42218 §5.6).
                from management_portal import permission_system

                permission_system.end_task_credentials(connection, stream_id, target)
                if splitting:
                    connection.execute(
                        "UPDATE conversation_input_states SET group_id=NULL,group_position=NULL "
                        "WHERE resident_id=%s AND group_id=%s", (stream_id, target),
                    )
                    return value
            if members:
                self._publish_members(connection, stream_id, members, settling)
            return value

        with self.events.protocol_scope(stream_id):
            value = self.state_store.database.write(write)
        if "reply_message_ids" in value:
            self._fill_work_many({stream_id: [value]})
            return value
        return self.with_replies(stream_id, [value])[0]

    def _publish_members(self, connection, resident_id, members, settling):
        for member in members:
            self._record_input_change(connection, resident_id, input_state_value(member), settling=settling)
        if settling is not None:
            from management_portal import permission_system

            ids = [m["message_id"] for m in members]
            self.state_store.mailbox_forget(resident_id, ids, places=("pending",), connection=connection)
            for mid in ids:
                permission_system.end_task_credentials(connection, resident_id, mid)

    def reconcile_completed_member(self, resident_id, execution_id, message_id, *, actor):
        """Repair only a detached member whose delivery and exact group execution are both final."""
        from management_portal import permission_system

        def write(connection):
            if not permission_system.allows_roles(actor, [("@manage", resident_id)]):
                raise PermissionError(resident_id)
            facts = transaction_facts.execution_input_work_states(connection, resident_id, execution_id)
            work = facts.get(message_id) or {}
            primary = work.get("primary_message_id")
            if (not primary or primary == message_id or work.get("kind") != "primary"
                    or work.get("state") != "completed" or work.get("delivery") != "delivered"
                    or work.get("execution_id") != execution_id or facts.get(primary) != work):
                return False
            # The original group order cannot be reconstructed from execution membership.
            # Keep the position unknown. Do not replay the primary's terminal event.
            member = connection.execute("""
                UPDATE conversation_input_states i SET state='completed',group_id=p.message_id,
                    updated_at=p.updated_at,error_json='{}'
                FROM conversation_input_states p
                WHERE p.resident_id=%s AND p.message_id=%s AND p.state='completed'
                  AND i.resident_id=p.resident_id AND i.message_id=%s AND i.state='queued'
                  AND i.group_id IS NULL AND i.updated_at <= p.updated_at
                  AND NOT EXISTS (SELECT FROM resident_mailbox b
                      WHERE b.resident_id=i.resident_id AND b.message_id=i.message_id)
                  AND NOT EXISTS (SELECT FROM resident_execution_work w
                      WHERE w.resident_id=i.resident_id AND w.input_message_id=i.message_id)
                RETURNING i.*
            """, (resident_id, primary, message_id)).fetchone()
            if not member:
                return False
            settling = unread.settlement(self.messages, connection, resident_id, [message_id], "completed")
            self._publish_members(connection, resident_id, [member], settling)
            return True

        with self.events.protocol_scope(resident_id):
            return self.state_store.database.write(write)

    def resolve_verified_delivery(self, resident_id: str, message_id: str, failed_at: str,
                                  reviewer: str, review_id: str) -> bool:
        """Advance the current input projection after explicit verification of original delivery."""
        def write(connection):
            row = connection.execute(
                "UPDATE conversation_input_states SET state='completed',error_json='{}',updated_at=now() "
                "WHERE resident_id=%s AND message_id=%s AND state='failed' AND updated_at=%s RETURNING *",
                (resident_id, message_id, failed_at),
            ).fetchone()
            if row is None:
                return False
            self._record_input_change(connection, resident_id, input_state_value(row), verified_delivery={
                "reviewer": reviewer, "review_message_id": review_id, "failed_at": failed_at,
            })
            return True

        with self.events.protocol_scope(resident_id):
            return self.state_store.database.write(write)

    def publish_archived_input_state(self, resident_id: str, message_id: str) -> None:
        """Finish the input projection after its terminal turn has been archived.

        The receipt lookup and commit share the Conversation scope with requeue;
        a reopened input or new active turn must retain its current state.
        """
        with self.events.protocol_scope(resident_id):
            key = (resident_id, message_id)
            receipt = self.state_store.terminal_input_receipts([key]).get(key)
            if receipt:
                self.set_input_state(resident_id, message_id, receipt["outcome"], updated_at=receipt["finished_at"])


    def with_replies(self, resident_id: str, values: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
        """Attach final replies and current execution work to detached input states."""

        self._with_replies_many({resident_id: values})
        return list(values)

    def _with_replies_many(self, values_by_resident: Mapping[str, Sequence[dict[str, Any]]]) -> None:
        self._fill_replies_many(values_by_resident)
        self._fill_work_many(values_by_resident)

    def _fill_work_many(self, values_by_resident: Mapping[str, Sequence[dict[str, Any]]]) -> None:
        """Delivery terminality and an immutable execution's work are separate facts.

        AgentData owns the accepted input/control/turn relationship. Never
        follow a main message's latest state: it may already be another attempt.
        """
        for resident_id, values in values_by_resident.items():
            if not values:
                continue
            ids = [str(value["message_id"]) for value in values]
            connection = self.state_store.database._current_connection()
            if connection is not None and connection.in_transaction:
                work = transaction_facts.input_work_states(connection, resident_id, ids)
            else:
                work = self.agent_data.input_work_states(resident_id, ids)
            # Only queued deliveries may need Mailbox evidence. Never
            # query the whole page of completed turns for queue membership.
            pending_ids = [str(value["message_id"]) for value in values if value.get("state") == "queued"]
            queued = {item["message_id"]: item for item in self.state_store.mailbox_entries(
                [resident_id], message_ids=pending_ids, places=("pending", "queue", "group"),
            )} if pending_ids else {}
            for value in values:
                identity = str(value["message_id"])
                fact = work.get(identity) or {
                    "state": "unknown", "kind": "unknown", "delivery": "unknown", "updated_at": "",
                }
                if fact.get("state") == "unknown" and not fact.get("execution_id"):
                    pending = queued.get(identity)
                    if value.get("state") == "queued" and pending:
                        fact = {"state": "queued", "kind": "primary", "delivery": "pending",
                                "primary_message_id": pending.get("group_id") or identity,
                                "updated_at": pending["updated_at"]}
                    elif (value.get("state") == "cancelled"
                          and (value.get("error") or {}).get("code") == "queue_withdrawn"):
                        fact = {"state": "cancelled", "kind": "primary", "delivery": "pending",
                                "primary_message_id": value["error"].get("grouped_into_message_id") or identity,
                                "updated_at": value["updated_at"]}
                value["work"] = copy.deepcopy(fact)

    def publish_execution_work(self, resident_id: str, execution_id: str) -> None:
        """Advance live input work via the existing ordered Conversation log.

        This never rewrites an input terminal. Under the Conversation fence,
        read the exact Execution again so a late running callback cannot publish
        a cached pre-terminal fact after another callback published completion.
        """
        with self.events.protocol_scope(resident_id):
            def write(connection: Any) -> None:
                work = transaction_facts.execution_input_work_states(connection, resident_id, execution_id)
                if not work:
                    return
                rows = connection.execute("""
                    SELECT i.*, previous.work
                    FROM conversation_input_states i
                    LEFT JOIN LATERAL (
                        SELECT e.payload_json->'input_state'->'work' AS work
                        FROM conversation_events e
                        WHERE e.resident_id=i.resident_id AND e.event_type=%s
                          AND e.subject_id=i.message_id
                        ORDER BY e.cursor DESC LIMIT 1
                    ) previous ON TRUE
                    WHERE i.resident_id=%s AND i.message_id=ANY(%s)
                    ORDER BY i.message_id
                """, (INPUT_STATE_CHANGED, resident_id, list(work))).fetchall()
                changes = []
                for row in rows:
                    fact = work[row["message_id"]]
                    # Unknown can invalidate a previously credible binding
                    # after a turn change. It is itself a live work update.
                    if row["work"] == fact or (row["work"] is None and fact.get("state") == "unknown"):
                        continue
                    changes.append({**input_state_value(row), "work": fact})
                self.events.record_work_changes(connection, resident_id, changes)

            self.state_store.database.write(write)

    def _fill_replies_many(self, values_by_resident: Mapping[str, Sequence[dict[str, Any]]]) -> None:
        finished = {
            resident_id: [str(value["message_id"]) for value in values if value.get("state") in TERMINAL_INPUT_STATES]
            for resident_id, values in values_by_resident.items()
        }
        finished = {resident_id: ids for resident_id, ids in finished.items() if ids}
        connection = self.state_store.database._current_connection()
        if finished and connection is not None and connection.in_transaction:
            replies = transaction_facts.chat_final_replies_many(connection, finished)
        else:
            replies = self.agent_data.chat_final_replies_many(finished) if finished else {}
        for resident_id, values in values_by_resident.items():
            for value in values:
                value["reply_message_ids"] = final_reply(
                    value.get("state"), replies.get(resident_id, {}).get(str(value["message_id"])),
                )

    def reopen_input(self, resident_id: object, message_id: object, *, routing_retry: bool = False) -> dict[str, Any]:
        value = self.reopen_input_status(resident_id, message_id, routing_retry=routing_retry)
        return self.with_replies(required_resident_id(resident_id), [value])[0]

    def reopen_input_status(self, resident_id: object, message_id: object, *, routing_retry: bool = False) -> dict[str, Any]:
        """Put a finished input back to ``queued`` for a Mailbox requeue (decision_15f7df737ed5).

        Every other writer keeps an input's first terminal state (see
        ``set_input_state``); only putting a stopped or failed round back
        reopens one.  The reopened input has no error, and the Conversation
        keeps the notices of the round that ended.
        """

        stream_id = required_resident_id(resident_id)
        target = str(message_id or "").strip()
        if not target:
            raise ValueError("Input State requires message_id")

        def write(connection: Any) -> dict[str, Any]:
            self.events.ensure_conversation(connection, stream_id)
            current = connection.execute(
                'SELECT state, updated_at FROM conversation_input_states WHERE resident_id = %s AND message_id = %s',
                (stream_id, target),
            ).fetchone()
            if current is None:
                raise KeyError(target)
            observed = {"message_id": target, "state": str(current["state"]),
                        "updated_at": iso_time(current["updated_at"])}
            if observed["state"] == "queued":
                return observed
            if observed["state"] not in TERMINAL_INPUT_STATES:
                raise ValueError(f"Input {target} is {current['state']}, not finished")
            from . import delivery_storage
            delivery_storage.reopen(connection, stream_id, target)
            # A requeue supersedes the receipt even within the same clock tick.
            reopened_at = max(datetime.fromisoformat(utc_now().replace("Z", "+00:00")),
                              datetime.fromisoformat(observed["updated_at"].replace("Z", "+00:00")) + timedelta(milliseconds=1))
            value = {"message_id": target, "state": "queued",
                     "updated_at": iso_time(reopened_at)}
            connection.execute(
                'UPDATE conversation_input_states SET state = %s, error_json = %s, '
                'updated_at = %s WHERE resident_id = %s AND message_id = %s',
                ("queued", compact_json({}), value["updated_at"], stream_id, target),
            )
            self._record_input_change(connection, stream_id, value, **({"routing_retry": True} if routing_retry else {}))
            return value

        with self.events.protocol_scope(stream_id):
            return self.state_store.database.write(write)

    def record_accepted_input(self, connection, resident_id: str, message_id: str) -> None:
        """Commit the initial receipt/event with admission, without reading projections."""
        value = {"message_id": message_id, "state": "queued", "updated_at": iso_time(instant(utc_now()))}
        self.events.record_event(connection, resident_id, INPUT_STATE_CHANGED, {"input_state": value},
                                 subject_id=message_id, initial_input=True)

    def input_status(self, resident_id: object, message_id: object) -> dict[str, Any]:
        """Current delivery receipt without resolving display replies or Execution work."""
        key = (required_resident_id(resident_id), str(message_id or "").strip())
        # An individual receipt is also read immediately after a relay or
        # cancellation. A queued notification can still describe the prior state.
        found = self._input_statuses([key])
        if key not in found:
            raise KeyError(key[1])
        return found[key]

    def input_state(self, resident_id: object, message_id: object) -> dict[str, Any]:
        status = self.input_status(resident_id, message_id)
        return self.with_replies(required_resident_id(resident_id), [status])[0]

    def routing_retry_at(self, resident_id: str, message_id: str) -> str:
        """Use the reopened input receipt clock shared by retry arrivals."""
        return self.routing_retry_times(resident_id, [message_id]).get(message_id, "")

    def routing_retry_times(self, resident_id, message_ids):
        with self.state_store.database.read() as connection:
            rows = connection.execute("""SELECT DISTINCT ON(subject_id) subject_id,
                payload_json->'input_state'->>'updated_at' AS reopened_at FROM conversation_events
                WHERE resident_id=%s AND event_type=%s AND subject_id=ANY(%s)
                AND payload_json->>'routing_retry'='true' ORDER BY subject_id,cursor DESC""",
                (resident_id, INPUT_STATE_CHANGED, list(message_ids))).fetchall()
        return {row["subject_id"]: row["reopened_at"] or "" for row in rows}

    def input_states_by_id(
        self, requests: Sequence[tuple[str, str]],
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Resolve the requested input states and terminal receipts in batches."""
        return self._selected_states(requests, include_work=True)

    def input_results_by_id(self, requests):
        """Only delivery results and reply identities, without live Execution work."""
        return self._selected_states(requests, include_work=False)

    def _selected_states(self, requests, *, include_work):
        result = self.input_statuses_by_id(requests)
        values: dict[str, list[dict[str, Any]]] = {}
        for (resident, _), value in result.items():
            values.setdefault(resident, []).append(value)
        self._fill_replies_many(values)
        if include_work:
            self._fill_work_many(values)
        return result

    def input_statuses_by_id(
        self, requests: Sequence[tuple[str, str]], *, fresh: bool = False,
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Delivery outcomes without loading display replies or work details."""
        requested = list(dict.fromkeys(requests))
        if not requested:
            return {}
        from management_common.state.notifications import generations
        from copy import deepcopy
        db = self.state_store.database
        if fresh or db._current_connection() is not None:
            return self._input_statuses(requested)
        keys = tuple(f"{db.schema}:input_status:{rid}" for rid in sorted({r for r, _ in requested}))
        return deepcopy(self.status_cache.read(tuple(requested), keys, lambda: self._input_statuses(requested),
                                               clock=generations(db.dsn)))

    def _input_statuses(self, requested):
        with self.state_store.database.read() as connection:
            rows = connection.execute(
                "SELECT state.resident_id,state.message_id,state.state,state.error_json,state.updated_at "
                "FROM conversation_input_states state "
                "JOIN unnest(%s::text[],%s::text[]) requested(resident_id,message_id) "
                "USING(resident_id,message_id)",
                ([resident for resident, _ in requested], [message for _, message in requested]),
            ).fetchall()
        values: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            values.setdefault(str(row["resident_id"]), []).append(input_state_value(row))
        return {(resident, value["message_id"]): value for resident, items in values.items() for value in items}

    def reply_rounds(
        self, requests: Sequence[tuple[str, str]], *, limit: int = 20,
        _display_blocks: bool = False,
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """Selected rounds, retained replies, and cancellation before delivery (withdrawal)."""
        requested = list(dict.fromkeys(requests))
        states = self.input_states_by_id(requested)
        windows: dict[str, dict[str, str]] = {}
        final_ids: dict[tuple[str, str], list[str]] = {}
        for resident, message in requested:
            state = states.get((resident, message), {})
            final = list(state.get("reply_message_ids") or []) if state.get("state") in TERMINAL_INPUT_STATES else []
            final_ids[(resident, message)] = final
            windows.setdefault(resident, {})[message] = final[-1] if final else ""
        read_replies = self.agent_data.chat_reply_blocks_many if _display_blocks else self.agent_data.chat_replies_many
        replies = read_replies(windows, limit=limit)
        missing: dict[str, list[str]] = {}
        cancelled = []
        for key, final in final_ids.items():
            resident, message = key
            shown = {item["message_id"] for item in replies.get(resident, {}).get(message, [])}
            missing.setdefault(resident, []).extend(identity for identity in final[:limit] if identity not in shown)
            if states.get(key, {}).get("state") == "cancelled":
                # Pending inputs disappear when withdrawn. Check the durable
                # trace, not today's Chat: clearing Chat must not turn a
                # stopped execution into a withdrawal.
                cancelled.append(key)
        present = self.agent_data.trace_message_ordinals(cancelled) if cancelled else {}
        # A context reset hides old replies from Chat, but a finished Family
        # round still names its retained ending in the member's trace.
        wanted = list(dict.fromkeys((resident, identity)
                                    for resident, ids in missing.items() for identity in ids))
        retained = self.agent_data.trace_chat_messages_many(wanted) if wanted else {}
        result = {}
        for key in requested:
            resident, message = key
            outputs = list(replies.get(resident, {}).get(message, []))
            shown = {item["message_id"] for item in outputs}
            outputs.extend(retained[(resident, identity)] for identity in final_ids[key][:limit]
                           if identity not in shown and (resident, identity) in retained)
            if _display_blocks:
                outputs = [item for item in outputs
                           if (item.get("conversation_context", {}).get("request_message_id")
                               or item.get("display_reply_to_message_id") or item.get("reply_to_message_id")) == message]
            result[key] = {"input_state": states.get(key, {}),
                           "replies": [message_from_storage(item) for item in outputs]}
            if (states.get(key, {}).get("state") == "cancelled"
                    and (resident, message) not in present and not outputs):
                result[key]["withdrawn"] = True
        return result

    def input_states(
        self,
        resident_id: object,
        *,
        states: Sequence[str] = (),
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        values = self.input_statuses(resident_id, states=states, limit=limit)
        self._fill_replies_many({required_resident_id(resident_id): values})
        return values

    def input_statuses(
        self, resident_id: object, *, states: Sequence[str] = (), limit: int = 0,
    ) -> list[dict[str, Any]]:
        """Select delivery outcomes, keeping pending receipt reconciliation."""
        stream_id = required_resident_id(resident_id)
        requested_states = tuple(dict.fromkeys(
            str(item or "").strip().lower()
            for item in states
            if str(item or "").strip()
        ))
        if any(item not in INPUT_STATES for item in requested_states):
            raise ValueError("Invalid Resident input state")
        safe_limit = max(0, int(limit or 0))
        # Pending observations can have an archived terminal round. Resolve all
        # pending candidates before filtering; bound the already-terminal branch
        # independently so a limit cannot hide a newer recovered outcome.
        terminal_states = sorted(set(requested_states or INPUT_STATES) & TERMINAL_INPUT_STATES)
        statement = "SELECT * FROM conversation_input_states WHERE resident_id = %s AND state IN ('queued','running')"
        parameters: list[object] = [stream_id]
        if terminal_states:
            terminal_query = (
                "SELECT * FROM conversation_input_states WHERE resident_id = %s "
                "AND state = ANY(%s) ORDER BY updated_at DESC, message_id DESC"
            )
            parameters.extend([stream_id, terminal_states])
            if safe_limit:
                terminal_query += " LIMIT %s"
                parameters.append(safe_limit)
            statement = "(" + statement + ") UNION ALL (" + terminal_query + ")"
        with self.state_store.database.read() as connection:
            rows = connection.execute(statement, parameters).fetchall()
        values = [input_state_value(row) for row in rows]
        values = [value for value in values if not requested_states or value["state"] in requested_states]
        values.sort(key=outcome_order, reverse=True)
        if safe_limit:
            values = values[:safe_limit]
        return values

    def latest_notifiable_input_states_for_messages(
        self,
        message_ids_by_resident: Mapping[object, object],
    ) -> dict[str, dict[str, Any]]:
        """Read the latest reply or failure outcome, excluding control receipts."""

        requested = {
            required_resident_id(resident_id): tuple(dict.fromkeys(
                str(message_id or "").strip()
                for message_id in (
                    message_ids
                    if isinstance(message_ids, (list, tuple, set, frozenset))
                    else [message_ids]
                )
                if str(message_id or "").strip()
            ))
            for resident_id, message_ids in message_ids_by_resident.items()
            if str(resident_id or "").strip()
        }
        requested = {key: value for key, value in requested.items() if value}
        if not requested:
            return {}
        # Cover the first two reply probes (one newest input, then eight).
        window = 9
        large = {rid: set(ids) for rid, ids in requested.items() if len(ids) > window}
        if not large:
            with self.state_store.database.read() as connection:
                candidates = self._terminal_states(connection, requested)
            return self._latest_notifiable(candidates)
        with self.state_store.database.snapshot() as connection:
            candidates = {}
            # Probe the newest states, not the newest submitted inputs. An
            # old request completed late must win over an earlier outcome.
            recent = connection.execute(
                "SELECT r.id,q.* FROM unnest(%s::text[]) r(id) CROSS JOIN unnest(%s::text[]) t(state) "
                "CROSS JOIN LATERAL (SELECT s.* FROM conversation_input_states s WHERE s.resident_id=r.id "
                "AND s.state=t.state ORDER BY s.updated_at DESC LIMIT %s) q "
                "ORDER BY r.id,q.state,q.updated_at DESC",
                (list(large), sorted(TERMINAL_INPUT_STATES), window + 1),
            ).fetchall()
            truncated = {}
            for (rid, _), group in groupby(recent, key=lambda row: (row["resident_id"], row["state"])):
                rows = list(group)
                if len(rows) > window:
                    # Equal instants require the wider read to resolve ID ties.
                    floor = rows[-1]["updated_at"]
                    truncated[rid] = max(floor, truncated.get(rid, floor))
                candidates.setdefault(rid, []).extend(row for row in rows if row["message_id"] in large[rid])
            candidates = {rid: [input_state_value(row) for row in rows if rid not in truncated
                                or row["updated_at"] > truncated[rid]]
                          for rid, rows in candidates.items()}
            small = {rid: ids for rid, ids in requested.items() if rid not in large}
            candidates.update(self._terminal_states(connection, small))
        # Never tie up the reader's snapshot during the Execution probes.
        # If a probe misses, read *all* requested outcomes of that Resident
        # again: a previously checked input may have changed in the meantime.
        result = self._latest_notifiable(candidates)
        remaining = {rid: requested[rid] for rid in truncated if rid not in result}
        if remaining:
            with self.state_store.database.read() as connection:
                earlier = self._terminal_states(connection, remaining)
            result.update(self._latest_notifiable(earlier, batch_size=64))
        return result

    @staticmethod
    def _terminal_states(connection, requested):
        pairs = [(rid, mid) for rid, ids in requested.items() for mid in ids]
        if not pairs:
            return {}
        rows = connection.execute(
            "SELECT stored.* FROM unnest(%s::text[], %s::text[]) AS requested(resident_id, message_id) "
            "JOIN conversation_input_states stored USING (resident_id, message_id) WHERE state=ANY(%s)",
            (*map(list, zip(*pairs)), sorted(TERMINAL_INPUT_STATES)),
        ).fetchall()
        values = {}
        for row in rows:
            values.setdefault(row["resident_id"], []).append(input_state_value(row))
        return values

    def _latest_notifiable(self, values_by_resident, *, batch_size=1):
        values_by_resident = {rid: values for rid, values in values_by_resident.items() if values}
        # Start at the newest candidate. If it is only a control receipt, widen
        # the bounded window so long stretches of receipts do not cause one
        # database round trip per historical input. Stop each Resident at its
        # newest real outcome; ordinary conversations still resolve one input.
        # Each round costs a few fixed queries, so the window grows fast:
        # scheduled Residents and facades end many inputs with receipts only.
        for values in values_by_resident.values():
            values.sort(key=outcome_order)
        result: dict[str, dict[str, Any]] = {}
        while values_by_resident:
            batch = {resident_id: [values.pop() for _ in range(min(batch_size, len(values)))]
                     for resident_id, values in values_by_resident.items()}
            self._fill_replies_many(batch)
            reply_ids = list(dict.fromkeys(
                str(reply_id) for values in batch.values() for value in values
                if value["state"] == "completed" for reply_id in value["reply_message_ids"]
            ))
            agent_replies = {
                (header["agent_id"], header["message_id"]): header["reply_to_message_id"]
                for header in self.agent_data.chat_message_headers(list(batch), message_ids=reply_ids)
                if header["role"] == "agent" and header["has_content"]
            } if reply_ids else {}
            for resident_id, values in batch.items():
                for value in values:
                    if value["state"] == "completed":
                        value["reply_message_ids"] = [
                            reply_id for reply_id in value["reply_message_ids"]
                            if agent_replies.get((resident_id, reply_id)) == value["message_id"]
                        ]
                    if value["state"] != "completed" or value["reply_message_ids"]:
                        result[resident_id] = value
                        break
                if resident_id in result or not values_by_resident[resident_id]:
                    del values_by_resident[resident_id]
            batch_size = min(batch_size * 8, 64)
        return result

    def input_states_for_snapshot(
        self,
        connection: Any,
        resident_id: str,
        message_ids: Sequence[str],
    ) -> list[dict[str, Any]]:
        return self.with_replies(resident_id, self.snapshot_input_values(connection, resident_id, message_ids))

    def snapshot_input_values(
        self,
        connection: Any,
        resident_id: str,
        message_ids: Sequence[str],
    ) -> list[dict[str, Any]]:
        requested = list(dict.fromkeys(message_ids))
        active_states = sorted(INPUT_STATES - TERMINAL_INPUT_STATES)
        terminal_states = sorted(TERMINAL_INPUT_STATES)
        # Active inputs are needed even when their messages are off-page.
        # Seek them by state; do not read every historical terminal payload.
        rows = connection.execute(
            "SELECT * FROM conversation_input_states WHERE resident_id = %s "
            f"AND state IN ({','.join('%s' for _ in active_states)})",
            (resident_id, *active_states),
        ).fetchall()
        for offset in range(0, len(requested), 500):
            batch = requested[offset:offset + 500]
            rows.extend(connection.execute(
                "SELECT * FROM conversation_input_states WHERE resident_id = %s "
                f"AND message_id IN ({','.join('%s' for _ in batch)}) "
                f"AND state IN ({','.join('%s' for _ in terminal_states)})",
                (resident_id, *batch, *terminal_states),
            ).fetchall())
        rows.sort(key=lambda row: (row["updated_at"], str(row["message_id"])))
        return [input_state_value(row) for row in rows]
