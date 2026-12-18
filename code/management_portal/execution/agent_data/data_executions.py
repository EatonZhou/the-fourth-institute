"""Executions: the record of each provider call, its accepted input and its final reply."""
from __future__ import annotations

from .execution_facts import put_fact

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from management_common.terminal_status import TERMINAL_STATUSES, TERMINAL_STATUS_SQL
from management_common.database.time import instant, iso_time
from management_common.json_columns import json_value
from management_common.location_records import located_record

from .sequence_storage import member_positions_sql
from .record_values import json_document, utc_now
from .data_traces import ensure_agent_row
from ..conversation_projection import CHAT_PREDICATE, CHAT_SEGMENT, REPLY_SEGMENT


def _later_than(value: str, boundary: str) -> bool:
    """Whether an ISO timestamp is after another, whatever their precision."""

    try:
        return datetime.fromisoformat(value) > datetime.fromisoformat(boundary)
    except (TypeError, ValueError):
        return value > boundary


_ACCEPTANCE_FIELDS = "execution_id, agent_id, provider, provider_session_ref, provider_turn_id, status"
_EXECUTION_FIELDS = _ACCEPTANCE_FIELDS + (
    ", actor_ref, created_at, started_at, finished_at, usage_json, model, reasoning_effort, error"
)


def execution_with_inputs_in(connection, execution_id, *, prefix="", full=False):
    """One snapshot, ordered references, and no repeated execution payload per input."""
    fields = _EXECUTION_FIELDS + ", final_message_id, execution_submission" if full else "agent_id, status"
    row = connection.execute(
        f"SELECT {fields}, (SELECT jsonb_agg(jsonb_build_object("
        "'message_id', i.message_id, 'role', i.role, 'accepted_at', i.accepted_at) "
        "ORDER BY i.accepted_at, i.message_id) "
        f"FROM {prefix}execution_inputs i WHERE i.execution_id=e.execution_id) AS inputs "
        f"FROM {prefix}executions e WHERE e.execution_id=%s",
        (execution_id,),
    ).fetchone()
    if row is None:
        return None
    inputs = row["inputs"] or []
    for item in inputs:
        item["accepted_at"] = iso_time(instant(item["accepted_at"]))
    return dict(row, inputs=inputs)


def _execution_record(row: Any) -> dict[str, Any]:
    return {
        "execution_id": str(row["execution_id"]),
        "agent_id": str(row["agent_id"]),
        "actor_ref": str(row["actor_ref"]),
        "provider": str(row["provider"]),
        "provider_session_ref": str(row["provider_session_ref"] or ""),
        "provider_turn_id": str(row["provider_turn_id"]),
        "created_at": (iso_time(row["created_at"]) or ""),
        "started_at": (iso_time(row["started_at"]) or ""),
        "finished_at": (iso_time(row["finished_at"]) or ""),
        "status": str(row["status"]),
        "usage": located_record(row["usage_json"] or {}),
        "model": row["model"],
        "reasoning_effort": row["reasoning_effort"],
        "error": row["error"],
    }


def execution_turn_id(recorded: str, observed: str) -> str:
    """A worker can reattach to this turn, but a successor needs its own execution."""
    if recorded and observed and recorded != observed:
        raise ValueError("Execution is already bound to a different Provider turn")
    return observed or recorded


def record_execution_submission_in(connection: Any, request: Any, *, request_digest: str, submitted_at: str) -> None:
    """Persist validated request semantics in the admission transaction, without its body."""
    request.validate()
    if not re.fullmatch(r"[0-9a-f]{64}", request_digest):
        raise ValueError("Execution submission requires its original request digest")
    row = connection.execute("SELECT agent_id,actor_ref,provider FROM executions WHERE execution_id=%s FOR UPDATE",
                             (request.execution_id,)).fetchone()
    if row is None or (row["agent_id"], row["actor_ref"], row["provider"]) != (request.agent_id, request.actor, request.provider):
        raise ValueError("Execution submission does not match its immutable provenance")
    put_fact(connection, request.execution_id, kind="execution_submission", created_at=submitted_at,
                  data={"execution_id": request.execution_id,
                        "service_type": request.service_type, "operation": request.operation,
                        "request_digest": request_digest})

    # Resident requests are admitted before the provider expands runtime_settings.
    options = request.runtime_options
    settings = options.get("runtime_settings")
    if not isinstance(settings, Mapping):
        settings = {}
    model = options.get("model") or settings.get("model") or None
    effort = options.get("reasoning_effort") or settings.get("reasoning_effort") or None
    if model or effort:
        connection.execute(
            "UPDATE executions SET model=COALESCE(model,%s), reasoning_effort=COALESCE(reasoning_effort,%s) "
            "WHERE execution_id=%s AND ((model IS NULL AND %s) OR (reasoning_effort IS NULL AND %s))",
            (model, effort, request.execution_id, bool(model), bool(effort)),
        )
    record_turn_continuation_in(connection, request, at=submitted_at)


def record_turn_continuation_in(connection: Any, request: Any, *, at: str) -> None:
    """Record the predecessor before graph linkage, and verify it again at admission."""
    continuation = request.metadata.get("execution_continuation")
    options = request.runtime_options
    if "execution_continuation" in options and options["execution_continuation"] != continuation:
        raise ValueError("Continuation options differ from the admitted relation")
    if continuation is not None:
        predecessor = continuation["predecessor_execution_id"]
        prior = connection.execute("""
            SELECT e.provider_turn_ended->'data' AS data_json FROM executions e
            WHERE e.provider_turn_ended IS NOT NULL AND e.execution_id=%s AND e.status='failed' AND e.actor_ref=%s
              AND e.agent_id=%s AND e.provider=%s
        """, (predecessor, request.actor,
              request.agent_id, request.provider)).fetchone()
        if not prior:
            raise ValueError("Continuation requires a failed predecessor with turn-end evidence")
        facts = located_record(prior["data_json"])
        if not facts.get("can_continue") or any(
            continuation.get(key) != facts.get(key) for key in ("reason", "input_received", "successor_turn_id")
        ):
            raise ValueError("Continuation differs from the predecessor's turn-end evidence")
        put_fact(connection, request.execution_id, kind="execution_continuation", created_at=at,
                      data={**continuation, "execution_id": request.execution_id})


def session_input_acceptance(
    connection: Any, session_ref: str, agent_id: str,
) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT input_accepted->'data' AS data_json FROM executions WHERE input_accepted IS NOT NULL AND provider_session_ref=%s AND agent_id=%s",
        (session_ref, agent_id),
    ).fetchone()
    return located_record(row["data_json"]) if row else None


def record_session_input_acceptance(
    connection: Any, execution: Mapping[str, Any],
) -> bool:
    """Keep one acceptance per session and Agent on its long-lived evidence execution."""
    session_ref = str(execution["provider_session_ref"] or "")
    turn_id = str(execution["provider_turn_id"] or "").strip()
    agent_id = str(execution["agent_id"])
    if not session_ref or not turn_id or session_input_acceptance(connection, session_ref, agent_id) is not None:
        return False
    session = connection.execute(
        'SELECT provider FROM provider_sessions WHERE provider_session_ref = %s FOR NO KEY UPDATE',
        (session_ref,),
    ).fetchone()
    if session is None or session["provider"] != execution["provider"]:
        raise ValueError("Session input acceptance requires the matching Provider Session")
    if session_input_acceptance(connection, session_ref, agent_id) is not None:
        return False
    at = utc_now()
    put_fact(connection, execution["execution_id"], kind="input_accepted", created_at=at,
        data={"provider_session_ref": session_ref,
              "agent_id": agent_id, "provider_turn_id": turn_id,
              "evidence_execution_id": str(execution["execution_id"]), "recorded_at": at})
    return True


def final_reply_rows(connection: Any, executions: Sequence[str]) -> list[Any]:
    """The final reply of each terminal Execution, which its writes record (executions.final_message_id).

    It reads the trace itself, not its message projection: the write that
    ends an Execution holds the Execution and not its trace.
    """
    if not executions:
        return []
    # Resolve against the Execution's complete current trace, never the
    # requested page. A partial fork must not turn an inherited progress
    # message into the parent Execution's final reply.  A final answer
    # repeating a message earlier in the trace is not shown (SHOWN_POSITION).
    return connection.execute(
            "WITH selected_executions AS MATERIALIZED ("
            "SELECT execution_id,usage_json,status,trace_sequence_id FROM executions "
            f"JOIN agent_trace_ids USING(agent_id) WHERE execution_id=ANY(%s) AND status IN {TERMINAL_STATUS_SQL}), "
            "replies AS ("
            "SELECT execution.*,segment.segment_id,segment.metadata_json,member.ordinal FROM selected_executions execution "
            "JOIN LATERAL (SELECT segment_key,segment_id,metadata_json FROM segments segment "
            f"WHERE segment.execution_id=execution.execution_id AND segment.execution_id<>'' AND {CHAT_SEGMENT} OFFSET 0) segment ON TRUE "
            f"JOIN LATERAL {member_positions_sql('segment.segment_key')} member ON member.sequence_id=execution.trace_sequence_id "
            "WHERE segment.metadata_json->>'kind' IS DISTINCT FROM 'final_answer' OR NOT EXISTS ("
            "SELECT 1 FROM LATERAL (SELECT segment_key FROM segments candidate "
            f"WHERE {CHAT_PREDICATE} AND metadata_json#>>'{{message,message_id}}'=segment.metadata_json#>>'{{message,message_id}}' "
            f"OFFSET 0) previous JOIN LATERAL {member_positions_sql('previous.segment_key')} earlier "
            "ON earlier.sequence_id=execution.trace_sequence_id AND earlier.ordinal<member.ordinal) "
            "UNION ALL SELECT execution.*, NULL AS segment_id,operation.metadata,position.ordinal "
            "FROM selected_executions execution JOIN positioned_operations position "
            "ON position.sequence_id=execution.trace_sequence_id "
            "JOIN agent_artifacts operation USING(operation_id) "
            "WHERE position.source_kind='notice' AND operation.kind='notice' AND operation.execution_id=execution.execution_id) "
            "SELECT DISTINCT ON (execution_id) execution_id,usage_json,segment_id, "
            "segment.metadata_json#>>'{message,message_id}' AS message_id FROM replies segment "
            f"WHERE {REPLY_SEGMENT} "
            "AND (segment.metadata_json#>>'{message,role}'='agent' OR "
            "segment.metadata_json->>'kind'='portal_notice') "
            "ORDER BY execution_id, CASE WHEN status='completed' AND "
            "segment.metadata_json#>>'{message,role}'='agent' THEN 0 "
            "WHEN status='completed' THEN 1 ELSE 0 END, ordinal DESC",
            (list(executions),),
        ).fetchall()


def refresh_final_reply(connection: Any, execution_id: str) -> None:
    if not execution_id:
        return
    # Delivery and completion can each commit without seeing the other's write.
    # Lock even a running execution so the second writer sees both facts.
    execution = connection.execute(
        "SELECT status FROM executions WHERE execution_id=%s FOR NO KEY UPDATE",
        (execution_id,),
    ).fetchone()
    if execution is None or execution["status"] not in TERMINAL_STATUSES:
        return
    rows = final_reply_rows(connection, [execution_id])
    if not rows:
        # Running Executions have no final reply. A terminal Execution may
        # legitimately have no displayed answer; the empty string records
        # that the projection was checked, unlike NULL (not backfilled).
        connection.execute(
            "UPDATE executions SET final_message_id='' WHERE execution_id=%s "
            f"AND status IN {TERMINAL_STATUS_SQL} AND final_message_id IS DISTINCT FROM ''",
            (execution_id,),
        )
        return
    connection.execute(
        "UPDATE executions SET final_message_id=%s WHERE execution_id=%s "
        f"AND status IN {TERMINAL_STATUS_SQL} AND final_message_id IS DISTINCT FROM %s",
        (str(rows[0]["message_id"] or ""), execution_id, str(rows[0]["message_id"] or "")),
    )


class ExecutionRecords:
    """Execution reservations, starts, provider facts and outcomes."""

    def __init__(self, database: Any) -> None:
        self.database = database

    def record_completion_details(self, execution_id: str, *, provider_response: Mapping | None,
                                  input_variant: Mapping | None, requested_model: str = "") -> None:
        """Save the completion receipt independently of any one trace occurrence."""
        details = {}
        if provider_response:
            details["provider_response"] = dict(provider_response)
        if input_variant is not None:
            details["input_variant"] = dict(input_variant)
        if requested_model:
            details["requested_model"] = requested_model
        if not details:
            return

        def write(connection):
            execution = connection.execute(
                "SELECT agent_id FROM executions WHERE execution_id=%s FOR UPDATE", (execution_id,),
            ).fetchone()
            if execution is None:
                raise KeyError(execution_id)
            put_fact(connection, execution_id, kind="execution_completion",
                          created_at=utc_now(), data=details)

        self.database.write(write)

    def record_subscription_native_link(
        self, *, execution_id: str, provider: str, account_id: str,
        backend_route_id: str, native_session_id: str, native_turn_id: str,
        accepted_turn: bool = False,
    ) -> str:
        """Keep native identity independently of a stateless context binding.

        Serialize on the execution, preserve observed fields on replay, and
        permit missing fields to be filled without inventing a native session.
        """
        if not all((execution_id, provider, account_id, backend_route_id)):
            raise ValueError("Subscription native link requires execution and account identity")
        native_session_id = str(native_session_id or "").strip()
        native_turn_id = str(native_turn_id or "").strip()
        if native_session_id == execution_id:
            native_session_id = ""
        operation_id = "subscription_native_link:" + execution_id

        def write(connection: Any) -> str:
            execution = connection.execute(
                "SELECT agent_id,provider,subscription_native_link->%s::text AS receipt "
                "FROM executions WHERE execution_id=%s FOR UPDATE", (operation_id, execution_id),
            ).fetchone()
            if execution is None:
                raise KeyError(execution_id)
            data = {"execution_id": execution_id,
                    "provider": provider, "account_id": account_id,
                    "backend_route_id": backend_route_id, "native_session_id": native_session_id,
                    "native_turn_id": native_turn_id}
            receipt = json_value(execution["receipt"]) if execution["receipt"] is not None else {}
            old = receipt.get("data", {})
            turns = list(old.get("native_turn_ids") or ([old["native_turn_id"]] if old.get("native_turn_id") else []))
            conflicts = {field for field in ("provider", "account_id", "backend_route_id", "native_session_id")
                         if old.get(field) and data[field] and old[field] != data[field]}
            if execution["provider"] != provider:
                conflicts.add("provider")
            if native_turn_id and turns and native_turn_id not in turns and not accepted_turn:
                conflicts.add("native_turn_id")
            if conflicts:
                # This operation is auxiliary evidence, not the execution's
                # binding authority. Preserve the first observation and flag
                # its incompleteness without aborting the running work.
                diagnostic = dict(old or data)
                diagnostic["identity_status"] = "incomplete"
                diagnostic["conflict_fields"] = sorted(set(old.get("conflict_fields") or []) | conflicts)
                diagnostic.setdefault("raw_locator", {"account_id": diagnostic["account_id"],
                                                       "native_session_id": diagnostic["native_session_id"]})
                data = diagnostic
            else:
                for field in ("provider", "account_id", "backend_route_id", "native_session_id"):
                    data[field] = old.get(field) or data[field]
                if native_turn_id and native_turn_id not in turns:
                    turns.append(native_turn_id)
                # The original accepted turn remains stable; continuations are
                # independently accepted turns of the same account and session.
                data["native_turn_id"] = old.get("native_turn_id") or native_turn_id
                if len(turns) > 1:
                    data["native_turn_ids"] = turns
                data["identity_status"] = "observed" if data["native_session_id"] else "unavailable"
                if old.get("conflict_fields"):
                    data.update(identity_status="incomplete", conflict_fields=old["conflict_fields"])
                data["raw_locator"] = {**(old.get("raw_locator") or {}), "account_id": data["account_id"],
                                       "native_session_id": data["native_session_id"]}
                data = {**old, **data}
            if data != old:
                entry = receipt or {"agent_id": execution["agent_id"], "session_ref": "", "created_at": utc_now()}
                connection.execute(
                    "UPDATE executions SET subscription_native_link = "
                    "coalesce(subscription_native_link, '{}'::jsonb) || jsonb_build_object(%s::text,%s::jsonb) "
                    "WHERE execution_id=%s", (operation_id, json_document({**entry, "data": data}), execution_id),
                )
            return operation_id

        return self.database.write(write)

    def reserve_execution(
        self, *, execution_id: str, agent_id: str, actor_ref: str, provider: str,
        created_at: str = "",
    ) -> dict[str, Any]:
        """Create the single execution identity before preparing its request.

        Preparation and pre-start cancellation are part of execution history.
        The queue and worker use this identity; they never allocate a second
        Resident job or turn identity.
        """
        if not all((execution_id, agent_id, actor_ref, provider)):
            raise ValueError("Execution reservation requires identity, agent, actor and provider")

        def write(connection: Any) -> dict[str, Any]:
            if re.fullmatch(r"resident_[0-9a-f]{12}", agent_id):
                ensure_agent_row(connection, agent_id, actor_ref=actor_ref)
            connection.execute(
                "INSERT INTO executions(execution_id,agent_id,actor_ref,provider,provider_session_ref,"
                "provider_turn_id,created_at,started_at,finished_at,status,usage_json) "
                "VALUES(%s,%s,%s,%s,NULL,'',%s,NULL,NULL,'preparing','{}') "
                "ON CONFLICT(execution_id) DO NOTHING",
                (execution_id, agent_id, actor_ref, provider, created_at or utc_now()),
            )
            row = connection.execute(f"SELECT {_EXECUTION_FIELDS} FROM executions WHERE execution_id=%s FOR UPDATE",
                                     (execution_id,)).fetchone()
            if (row["agent_id"], row["actor_ref"], row["provider"]) != (agent_id, actor_ref, provider):
                raise ValueError("Execution identity refers to different immutable provenance")
            return _execution_record(row)

        return self.database.write(write)

    def queue_execution(self, execution_id: str) -> None:
        """Mark request admission; retries cannot rewind a started execution."""
        def write(connection: Any) -> None:
            row = connection.execute("SELECT status FROM executions WHERE execution_id=%s FOR UPDATE", (execution_id,)).fetchone()
            if row is None:
                raise KeyError(execution_id)
            if row["status"] == "preparing":
                connection.execute("UPDATE executions SET status='queued' WHERE execution_id=%s", (execution_id,))
        self.database.write(write)

    def begin_execution(
        self,
        *,
        execution_id: str,
        agent_id: str,
        actor_ref: str,
        provider: str,
        started_at: str,
    ) -> dict[str, Any]:
        clean_execution_id = str(execution_id or "").strip()
        if not clean_execution_id:
            raise ValueError("Execution identity is required")
        identity = (
            str(agent_id or ""),
            str(actor_ref or ""),
            str(provider or ""),
            instant(started_at or utc_now()),
        )

        def write(connection: Any) -> dict[str, Any]:
            existing = connection.execute(
                f'SELECT {_EXECUTION_FIELDS} FROM executions WHERE execution_id = %s FOR UPDATE',
                (clean_execution_id,),
            ).fetchone()
            if existing is not None:
                existing_identity = (
                    str(existing["agent_id"]),
                    str(existing["actor_ref"]),
                    str(existing["provider"]),
                )
                if existing_identity != identity[:3]:
                    raise ValueError(
                        "Execution identity refers to different immutable provenance"
                    )
                if existing["status"] in {"preparing", "queued"}:
                    existing = connection.execute(
                        f"UPDATE executions SET status='running',started_at=%s WHERE execution_id=%s RETURNING {_EXECUTION_FIELDS}",
                        (identity[3], clean_execution_id),
                    ).fetchone()
                elif existing["started_at"] != identity[3]:
                    raise ValueError("Execution identity refers to different immutable provenance")
                return _execution_record(existing)
            if re.fullmatch(r"resident_[0-9a-f]{12}", agent_id):
                ensure_agent_row(connection, agent_id, actor_ref=actor_ref)
            created = connection.execute(
                "INSERT INTO executions(execution_id,agent_id,actor_ref,provider,provider_session_ref,"
                "provider_turn_id,created_at,started_at,finished_at,status,usage_json) "
                "VALUES(%s,%s,%s,%s,NULL,'',%s,%s,NULL,'running','{}') "
                f"RETURNING {_EXECUTION_FIELDS}",
                (
                    clean_execution_id,
                    identity[0],
                    identity[1],
                    identity[2],
                    identity[3],
                    identity[3],
                ),
            ).fetchone()
            if created is None:
                raise RuntimeError("Execution creation did not produce a record")
            return _execution_record(created)

        return self.database.write(write)

    def bind_execution_provider_session(
        self,
        execution_id: str,
        *,
        provider_session_ref: str,
    ) -> None:
        def write(connection: Any) -> None:
            execution = connection.execute(
                f'SELECT {_ACCEPTANCE_FIELDS} FROM executions WHERE execution_id = %s FOR UPDATE',
                (str(execution_id or ""),),
            ).fetchone()
            if execution is None:
                raise KeyError(execution_id)
            session = connection.execute(
                'SELECT provider FROM provider_sessions WHERE provider_session_ref = %s',
                (str(provider_session_ref or ""),),
            ).fetchone()
            if session is None:
                raise KeyError(provider_session_ref)
            if str(session["provider"]) != str(execution["provider"]):
                raise ValueError("Execution and Provider Session use different providers")
            current = str(execution["provider_session_ref"] or "")
            requested = str(provider_session_ref or "")
            if current and current != requested:
                raise ValueError("Execution is already bound to a different Provider Session")
            if not current:
                connection.execute(
                    'UPDATE executions SET provider_session_ref = %s WHERE execution_id = %s',
                    (requested, str(execution_id or "")),
                )
            record_session_input_acceptance(
                connection, {**dict(execution), "provider_session_ref": requested},
            )

        self.database.write(write)

    def record_input_acceptance(
        self, execution_id: str, *, agent_id: str, provider_turn_id: str,
    ) -> None:
        turn_id = str(provider_turn_id or "").strip()
        if not turn_id:
            raise ValueError("Provider input acceptance requires a turn identity")

        def write(connection: Any) -> None:
            execution = connection.execute(
                f'SELECT {_ACCEPTANCE_FIELDS} FROM executions WHERE execution_id = %s FOR UPDATE',
                (execution_id,),
            ).fetchone()
            if execution is None or execution["agent_id"] != agent_id:
                raise KeyError(execution_id)
            execution_turn_id(execution["provider_turn_id"], turn_id)
            if execution["provider_turn_id"] == turn_id:
                record_session_input_acceptance(connection, execution)
                return
            if execution["status"] != "running":
                raise ValueError("Execution terminal fact cannot be changed")
            connection.execute(
                'UPDATE executions SET provider_turn_id = %s WHERE execution_id = %s',
                (turn_id, execution_id),
            )
            record_session_input_acceptance(
                connection, {**dict(execution), "provider_turn_id": turn_id},
            )

        self.database.write(write)

    def finish_execution(self, execution_id: str, *, status: str, finished_at: str = "",
                         usage: Mapping[str, Any] | None = None, provider_turn_id: str = "",
                         only_if_running: bool = False) -> bool:
        return self.database.write(lambda connection: self.finish_execution_in(
            connection, execution_id, status=status, finished_at=finished_at, usage=usage,
            provider_turn_id=provider_turn_id, only_if_running=only_if_running))

    def finish_execution_in(self, connection: Any, execution_id: str, *, status: str,
                            finished_at: str = "", usage: Mapping[str, Any] | None = None,
                            provider_turn_id: str = "", only_if_running: bool = False) -> bool:
        """Finalize in a transaction whose search path addresses Agent tables."""
        clean_status = str(status or "").strip()
        if clean_status not in TERMINAL_STATUSES:
            raise ValueError(f"invalid terminal Execution status: {clean_status}")
        row = connection.execute(
            f'SELECT {_ACCEPTANCE_FIELDS}, finished_at, usage_json, final_message_id '
            'FROM executions WHERE execution_id = %s FOR UPDATE',
            (str(execution_id or ""),),
        ).fetchone()
        if row is None:
            raise KeyError(execution_id)
        desired_finished_at = instant(finished_at or row["finished_at"] or utc_now())
        desired_turn_id = execution_turn_id(row["provider_turn_id"], provider_turn_id)
        desired_usage = json_document(dict(usage or {}))
        if only_if_running and row["status"] != "running":
            return False
        if str(row["status"]) in TERMINAL_STATUSES:
            # Maintenance enumerates running rows before reading Scheduler.
            # A Worker may have finalized this row in that interval.
            if only_if_running:
                return False
            reported = located_record(row["usage_json"] or {})
            # The Scheduler's count is added after the Worker's terminal fact.
            reported.pop("accounted", None)
            current = (
                str(row["status"]),
                row["finished_at"],
                str(row["provider_turn_id"]),
                reported,
            )
            desired = (
                clean_status,
                desired_finished_at,
                desired_turn_id,
                json_value(desired_usage),
            )
            if current != desired:
                raise ValueError("Execution terminal fact cannot be changed")
            record_session_input_acceptance(connection, row)
            if row["final_message_id"] is None:
                refresh_final_reply(connection, str(execution_id or ""))
            return False
        connection.execute(
            '\n                UPDATE executions\n                SET finished_at = %s, status = %s, usage_json = %s,\n                    provider_turn_id = %s\n                WHERE execution_id = %s\n                ',
            (
                desired_finished_at,
                clean_status,
                desired_usage,
                desired_turn_id,
                str(execution_id or ""),
            ),
        )
        record_session_input_acceptance(
            connection, {**dict(row), "provider_turn_id": desired_turn_id},
        )
        refresh_final_reply(connection, str(execution_id or ""))
        return True

    def record_execution_output(self, execution_id: str, *, usage: Mapping[str, Any] | None = None,
                                provider_turn_id: str = "") -> None:
        """Persist Provider output metadata; the scheduler owns the terminal outcome."""
        def write(connection):
            row = connection.execute(f"SELECT {_ACCEPTANCE_FIELDS}, usage_json FROM executions WHERE execution_id=%s FOR UPDATE",
                                     (execution_id,)).fetchone()
            if row is None:
                raise KeyError(execution_id)
            if row["status"] in TERMINAL_STATUSES:
                return
            turn = execution_turn_id(row["provider_turn_id"], provider_turn_id)
            encoded = json_document(dict(usage or {}))
            if turn != row["provider_turn_id"] or row["usage_json"] != json_value(encoded):
                connection.execute("UPDATE executions SET usage_json=%s,provider_turn_id=%s WHERE execution_id=%s",
                                   (encoded, turn, execution_id))
            record_session_input_acceptance(connection,{**dict(row),"provider_turn_id":turn})
        self.database.write(write)

    def record_accounted_usage(self, execution_id: str, usage: Mapping[str, Any]) -> bool:
        """Keep what the Scheduler counted for an ended Execution's Provider requests.

        A Provider turn may make several model requests. The Scheduler counts
        them across Worker handovers, including requests before a failure.
        """

        counted = {key: value for key, value in dict(usage or {}).items() if isinstance(value, int) and value > 0}
        if not counted:
            return False

        def write(connection: Any) -> bool:
            row = connection.execute(
                'SELECT status, usage_json FROM executions WHERE execution_id = %s FOR UPDATE',
                (str(execution_id or ""),),
            ).fetchone()
            if row is None or str(row["status"]) == "running":
                return False
            usage_payload = located_record(row["usage_json"] or {})
            if usage_payload.get("accounted") == counted:
                return False
            usage_payload["accounted"] = counted
            connection.execute(
                'UPDATE executions SET usage_json = %s WHERE execution_id = %s',
                (json_document(usage_payload), str(execution_id or "")),
            )
            return True

        return self.database.write(write)

    def active_provider_sessions(self, provider: str, *, active_since: str) -> list[dict[str, Any]]:
        """Routes to inspect for transcript changes, without loading execution histories."""
        with self.database.read() as connection:
            rows = connection.execute(
                """WITH active AS MATERIALIZED (
                       SELECT DISTINCT provider_session_ref FROM executions
                       WHERE provider=%s AND provider_session_ref IS NOT NULL
                         AND (finished_at IS NULL OR finished_at >= %s)
                   )
                   SELECT s.backend_session_id, s.backend_route_id, b.binding_id, s.created_at
                   FROM active JOIN provider_sessions s USING(provider_session_ref)
                   LEFT JOIN provider_bindings b USING(provider_session_ref)
                   WHERE s.backend_session_id <> ''""", (provider, active_since),
            ).fetchall()
        return [{"backend_session_id": row["backend_session_id"], "backend_route_id": row["backend_route_id"],
                 "binding_ids": [row["binding_id"]] if row["binding_id"] else [],
                 "created_at": iso_time(row["created_at"])} for row in rows]

    def provider_session_executions(
        self, provider: str, *, active_since: str, session_ids: list[str],
    ) -> list[dict[str, Any]]:
        """The Provider sessions with an Execution running or ended since ``active_since``.

        Each session lists its route, when Portal recorded it, the bindings
        that use it and the time span of each of those Executions.
        """

        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT session.backend_session_id, session.backend_route_id, session.created_at AS session_created_at, "
                "execution.agent_id, execution.started_at, execution.finished_at, binding.binding_id "
                "FROM executions execution JOIN provider_sessions session USING (provider_session_ref) "
                "LEFT JOIN provider_bindings binding USING (provider_session_ref) "
                "WHERE execution.provider = %s AND session.backend_session_id = ANY(%s) "
                "AND (execution.finished_at IS NULL OR execution.finished_at >= %s) "
                "ORDER BY session.backend_session_id, execution.started_at",
                (provider, session_ids, active_since),
            ).fetchall()
        sessions: dict[str, dict[str, Any]] = {}
        for row in rows:
            session = sessions.setdefault(str(row["backend_session_id"]), {
                "backend_session_id": str(row["backend_session_id"]),
                "backend_route_id": str(row["backend_route_id"] or ""),
                "agent_id": str(row["agent_id"]),
                "created_at": (iso_time(row["session_created_at"]) or ""),
                "binding_ids": [row["binding_id"]] if row["binding_id"] else [],
                "executions": [],
            })
            session["executions"].append(((iso_time(row["started_at"]) or ""), (iso_time(row["finished_at"]) or "")))
        return list(sessions.values())

    def input_diagnostics(self, execution_id: str, *, agent_id: str, message_id: str) -> dict[str, Any]:
        """Project durable facts for an authorized, exactly admitted input without content."""
        from ..contracts import AGENT_SESSION_OPERATIONS, EXECUTION_SERVICE_TYPES, GENERATION_OPERATIONS

        if not all((execution_id, agent_id, message_id)):
            raise ValueError("Execution diagnostics requires the complete input association")
        with self.database.snapshot() as connection:
            row = connection.execute(
                "SELECT e.status,e.created_at,e.started_at,e.finished_at,"
                "NULLIF(e.provider_session_ref,'') IS NOT NULL AS session_ref_recorded,"
                "NULLIF(e.provider_turn_id,'') IS NOT NULL AS turn_id_recorded,"
                "e.execution_submission IS NOT NULL AS submission_recorded,(e.execution_submission->>'at')::timestamptz AS submitted_at,"
                "e.execution_submission->'data'->>'service_type' AS service_type,e.execution_submission->'data'->>'operation' AS operation "
                "FROM executions e "
                "WHERE e.execution_id=%s AND e.agent_id=%s AND EXISTS "
                "(SELECT 1 FROM execution_inputs i WHERE i.execution_id=e.execution_id AND i.message_id=%s)",
                (execution_id, agent_id, message_id),
            ).fetchone()
        if row is None:
            raise KeyError(execution_id)
        service_type, operation = row['service_type'], row['operation']
        operations = (AGENT_SESSION_OPERATIONS if service_type == 'agent_session'
                      else GENERATION_OPERATIONS if service_type == 'chat_completion' else ())
        return {
            'status': row['status'],
            **{key: iso_time(row[key]) or 'unknown' for key in ('created_at', 'started_at', 'finished_at')},
            'execution_submission': {
                'recorded': bool(row['submission_recorded']),
                'submitted_at': iso_time(row['submitted_at']) or 'unknown',
                'service_type': service_type if service_type in EXECUTION_SERVICE_TYPES else 'unknown',
                'operation': operation if operation in operations else 'unknown',
            },
            'provider_link': {key: bool(row[key]) for key in ('session_ref_recorded', 'turn_id_recorded')},
        }

    def execution(self, execution_id: str) -> dict[str, Any] | None:
        with self.database.read() as connection:
            row = execution_with_inputs_in(connection, str(execution_id or ""), full=True)
            if row is None:
                return None
            submission = row["execution_submission"] or {}
            facts = submission.get("data") or {}
            return {**_execution_record(row), "final_message_id": str(row["final_message_id"] or ""),
                    "service_type": facts.get("service_type"), "operation": facts.get("operation"),
                    "submitted_at": iso_time(instant(submission["at"])) if submission else None,
                    "inputs": row["inputs"]}

    def binding_has_accepted_input(self, binding_id: str, *, agent_id: str) -> bool:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT e.input_accepted->'data' AS data_json FROM provider_bindings b "
                "JOIN executions e USING(provider_session_ref) "
                "WHERE b.binding_id=%s AND e.agent_id=%s AND e.input_accepted IS NOT NULL",
                (binding_id, agent_id),
            ).fetchone()
            return row is not None and located_record(row["data_json"]) is not None

    def running_executions(self) -> list[dict[str, Any]]:
        with self.database.read() as connection:
            rows = connection.execute(
                f"""
                SELECT {_EXECUTION_FIELDS} FROM executions
                WHERE status = 'running'
                ORDER BY started_at, execution_id
                """
            ).fetchall()
        return [_execution_record(row) for row in rows]

    def latest_provider_session_ref(self, agent_id: str, *, since: str = "") -> str:
        """The Provider session of the agent's most recent Execution, if any.

        A session exists here as soon as the Provider accepted input, even when
        the turn failed before the session was bound.  With ``since`` (the time
        the agent's context was cleared) only an Execution started after it
        counts: the sessions before it hold the context that was cleared.
        """

        clean_agent_id = str(agent_id or "").strip()
        if not clean_agent_id:
            return ""
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT provider_session_ref, started_at FROM executions "
                "WHERE agent_id = %s AND provider_session_ref <> '' "
                "ORDER BY started_at DESC LIMIT 1",
                (clean_agent_id,),
            ).fetchone()
        if row is None:
            return ""
        if since and not _later_than((iso_time(row["started_at"]) or ""), since):
            return ""
        return str(row["provider_session_ref"])
