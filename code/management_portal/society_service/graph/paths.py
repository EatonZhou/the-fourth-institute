"""Bounded graph activations and references to independent Agent executions.

Graph work is stored once, in typed path/step relations. Resident status and
output are read from Agent storage; accepting a Resident input ends propagation.
Finished paths are kept for RETENTION_DAYS, except each Effect's latest one.
"""
from __future__ import annotations

import json
import hashlib
import time
from management_common.clock import utc_now_iso_millis as now
from management_common.terminal_status import TERMINAL_STATUS_SQL
from management_common.database.time import decode_times, instant, iso_time
from management_common.location_records import located_record
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from management_portal.execution import transaction_facts
from . import path_storage as storage
from ..domain_ports import failure_notification_port
from management_portal.execution.input import continuations as input_continuations

TERMINAL = storage.TERMINAL
RETENTION_DAYS = 30
PRUNE_BATCH_SIZE = 200
_TRIGGER_RUNTIME_PAYLOAD_FIELDS = (
    "trigger_path_id", "trigger_step_id", "trigger_origin_path_id", "trigger_origin_id", "trigger_traversals",
)


def data_store():
    from ..state_store import get_lineage_data_store
    return get_lineage_data_store()


def execution_cause(resident_id: str, message_id: str) -> dict[str, str]:
    from ..execution_client import agent_data
    execution = agent_data.latest_input_execution(resident_id, message_id)
    if not execution or execution["status"] not in TERMINAL:
        raise ValueError("Resident completion requires its terminal Agent Execution")
    return {"kind": "execution", "id": execution["execution_id"]}


def begin_resident_output(lineage_id: str, resident_id: str, message_id: str, *, at: str, actor: str = ""):
    """An emitted packet begins fresh graph propagation after a Resident leaf."""
    from ..lineage import primitives as lineage_primitives
    cause = execution_cause(resident_id, message_id)
    from management_common.principal.principal_core import OperationIdentity
    from ..execution_client import agent_data
    from ..resident.conversation_stream import get_repository
    execution = agent_data.execution(cause["id"])
    business_ref = get_repository().message_business_ref(resident_id, message_id)
    inherited = trigger_context_for_resident_input(lineage_id, resident_id, message_id)
    event_payload = {"message_id": message_id, "execution_id": cause["id"], "cause": cause,
                     **({"input_business_ref": business_ref} if business_ref else {}),
                     **inherited}
    event = lineage_primitives.make_event(
        "resident.work_finished", subject_resident_id=resident_id, occurred_at=execution["finished_at"],
        identity=OperationIdentity.for_actor(actor or execution["actor_ref"]).to_dict(),
        payload=event_payload,
        correlation="packet:" + cause["id"],
    )
    identity = begin_event(lineage_id, resident_id, event.to_dict(), cause_kind="execution", cause_id=cause["id"])
    return lineage_primitives.normalize_event({**event.to_dict(), "payload": {**event.payload, "trigger_path_id": identity}})


def accepted_input(lineage_id: str, event_id: str) -> dict[str, Any]:
    """The Event input first accepted for this occurrence, or an empty mapping."""
    with data_store().database.transaction() as connection:
        row = connection.execute("SELECT input_json FROM trigger_paths WHERE trigger_path_id=%s",
                                 (storage.path_id(lineage_id, "event", event_id),)).fetchone()
    return located_record(row["input_json"]) if row else {}


def resident_terminal_event(lineage_id: str, event, resident_id: str, message_id: str):
    """Bind a completion occurrence to its original terminal execution once.

    The source/message occurrence is stable across delivery retries. Its first
    accepted fact remains authoritative even after that input is reopened or
    completed again; newer executions cannot replace its cause or payload.
    """
    from ..lineage import primitives as lineage_primitives
    from ..execution_client import agent_data

    accepted = accepted_input(lineage_id, event.id)
    if accepted:
        return lineage_primitives.normalize_event(accepted)
    status = {"resident.work_finished": "completed", "resident.work_failed": "failed",
              "resident.work_cancelled": "cancelled"}[event.type]
    execution = agent_data.terminal_input_execution(
        resident_id, message_id, status=status, observed_at=event.occurred_at,
    )
    if not execution:
        raise ValueError("Resident completion requires its terminal Agent Execution")
    cause = {"kind": "execution", "id": execution["execution_id"]}
    inherited = trigger_context_for_resident_input(lineage_id, resident_id, message_id)
    return lineage_primitives.normalize_event({**event.to_dict(), "payload": {
        **event.payload, "execution_id": execution["execution_id"], "cause": cause,
        **inherited,
    }})


def trigger_context_for_resident_input(
    lineage_id: str, resident_id: str, message_id: str,
) -> dict[str, Any]:
    """Carry trigger-origin counters through the Event caused by a delivered input."""
    with data_store().database.transaction() as connection:
        row = connection.execute(
            "SELECT p.input_json FROM trigger_path_steps s "
            "JOIN trigger_paths p USING(trigger_path_id) "
            "WHERE p.lineage_id=%s AND s.kind='resident' AND s.node_id=%s "
            "AND s.input_message_id=%s ORDER BY s.created_at DESC LIMIT 1",
            (lineage_id, resident_id, message_id),
        ).fetchone()
    if not row:
        return {}
    raw = located_record(row["input_json"])
    payload = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
    origin = str(payload.get("trigger_origin_id") or "")
    origin_path = str(payload.get("trigger_origin_path_id") or "")
    counts = payload.get("trigger_traversals")
    result: dict[str, Any] = {}
    if origin:
        result["trigger_origin_id"] = origin
    if origin_path:
        result["trigger_origin_path_id"] = origin_path
    if isinstance(counts, dict) and counts:
        result["trigger_traversals"] = deepcopy(counts)
    return result


def latest_traversals(lineage_id, groups):
    """For each visible group show the latest occurrence that traversed it."""
    if not groups:
        return {}
    with data_store().database.read() as connection:
        rows = connection.execute(
            """SELECT groups.name, latest.count FROM unnest(%s::text[]) AS groups(name)
               CROSS JOIN LATERAL (
                 SELECT input_json #> ARRAY['payload','trigger_traversals',groups.name] AS count
                 FROM trigger_paths WHERE lineage_id=%s
                   AND (input_json #> '{payload,trigger_traversals}') ? groups.name
                 ORDER BY occurred_at DESC, trigger_path_id DESC LIMIT 1
               ) latest""", (sorted(groups), lineage_id),
        ).fetchall()
    return {row["name"]: row["count"] for row in rows if type(row["count"]) is int}


def persist_trigger_context(lineage_id: str, event: Any) -> None:
    """Persist runtime-only counters on the root Event so later Resident outputs inherit them."""
    payload = dict(getattr(event, "payload", {}) or {})
    counts = payload.get("trigger_traversals")
    if not isinstance(counts, dict) or not counts:
        return
    path_id = str(payload.get("trigger_path_id") or "")
    if not path_id:
        return
    root_payload = {
        "trigger_origin_id": str(payload.get("trigger_origin_id") or path_id),
        "trigger_origin_path_id": str(payload.get("trigger_origin_path_id") or path_id),
        "trigger_traversals": counts,
    }
    with data_store().database.transaction() as connection:
        connection.execute(
            "UPDATE trigger_paths SET input_json=jsonb_set(" 
            "jsonb_set(jsonb_set(input_json, '{payload,trigger_origin_id}', %s::jsonb, true), "
            "'{payload,trigger_origin_path_id}', %s::jsonb, true), "
            "'{payload,trigger_traversals}', %s::jsonb, true), revision=revision+1 "
            "WHERE trigger_path_id=%s",
            (json.dumps(root_payload["trigger_origin_id"]), json.dumps(root_payload["trigger_origin_path_id"]),
             json.dumps(counts), path_id),
        )


def freeze_port_barriers(lineage_id: str, event: Any, groups: list[dict[str, Any]]) -> None:
    """Freeze every reached input group on the root path before a branch runs."""
    payload = dict(getattr(event, "payload", {}) or {})
    path_id = str(payload.get("trigger_origin_path_id") or payload.get("trigger_path_id") or "")
    if not path_id or not groups:
        return
    with data_store().database.transaction() as connection:
        row = connection.execute(
            "SELECT input_json FROM trigger_paths WHERE lineage_id=%s AND trigger_path_id=%s FOR UPDATE",
            (lineage_id, path_id),
        ).fetchone()
        if not row:
            raise ValueError("全部到齐等待组的根 Trigger Path 已不存在")
        root = located_record(row["input_json"])
        runtime = root.get("_port_runtime") if isinstance(root.get("_port_runtime"), dict) else {}
        barriers = runtime.get("barriers") if isinstance(runtime.get("barriers"), dict) else {}
        for item in groups:
            group_id = str(item.get("group_id") or "")
            target_id = str(item.get("target_id") or "")
            target_port = str(item.get("target_port") or "invoke")
            expected = list(dict.fromkeys(str(value) for value in item.get("expected_wire_ids") or [] if str(value)))
            if not expected:
                continue
            key = hashlib.sha256(f"{group_id}\0{target_id}\0{target_port}".encode("utf-8")).hexdigest()
            barrier = barriers.get(key)
            if barrier is None:
                barriers[key] = {
                    "group_id": group_id, "target_id": target_id, "target_port": target_port,
                    "expected_wire_ids": expected, "arrivals": {}, "completed": False,
                }
            elif set(str(value) for value in barrier.get("expected_wire_ids") or []) != set(expected):
                raise ValueError("同一触发来源的全部到齐等待组拓扑发生变化")
        runtime["barriers"] = barriers
        root["_port_runtime"] = runtime
        connection.execute(
            "UPDATE trigger_paths SET input_json=%s::jsonb,revision=revision+1 "
            "WHERE lineage_id=%s AND trigger_path_id=%s",
            (json.dumps(root, ensure_ascii=False), lineage_id, path_id),
        )


def clear_trigger_traversal(lineage_id: str, wire_id: str, traversal_group: str = "") -> int:
    """Reset one Route's persisted counter, including its shared traversal group."""
    with data_store().database.transaction() as connection:
        result = connection.execute(
            "UPDATE trigger_paths SET input_json=jsonb_set(input_json, "
            "'{payload,trigger_traversals}', "
            "(COALESCE(input_json #> '{payload,trigger_traversals}', '{}'::jsonb) - %s - %s), true), "
            "revision=revision+1 WHERE lineage_id=%s "
            "AND ((COALESCE(input_json #> '{payload,trigger_traversals}', '{}'::jsonb) ? %s) "
            "OR (COALESCE(input_json #> '{payload,trigger_traversals}', '{}'::jsonb) ? %s))",
            (wire_id, traversal_group or wire_id, lineage_id, wire_id, traversal_group or wire_id),
        )
        return int(getattr(result, "rowcount", 0) or 0)


def record_port_barrier(
    lineage_id: str,
    event: Any,
    *,
    group_id: str,
    target_id: str,
    target_port: str,
    expected_wire_ids: list[str],
    wire_id: str,
    packets: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Persist one frozen input-port arrival and return the once-only joined set."""
    event_payload = dict(getattr(event, "payload", {}) or {})
    path_id = str(event_payload.get("trigger_origin_path_id") or event_payload.get("trigger_path_id") or "")
    if not path_id:
        return None
    expected = list(dict.fromkeys(str(value) for value in expected_wire_ids if str(value)))
    if not expected or wire_id not in expected:
        raise ValueError("全部到齐输入不属于当前冻结等待组")
    key = hashlib.sha256(
        f"{group_id}\0{target_id}\0{target_port}".encode("utf-8")
    ).hexdigest()
    with data_store().database.transaction() as connection:
        row = connection.execute(
            "SELECT input_json FROM trigger_paths WHERE lineage_id=%s AND trigger_path_id=%s FOR UPDATE",
            (lineage_id, path_id),
        ).fetchone()
        if not row:
            raise ValueError("全部到齐输入的 Trigger Path 已不存在")
        root = located_record(row["input_json"])
        runtime = root.get("_port_runtime") if isinstance(root.get("_port_runtime"), dict) else {}
        barriers = runtime.get("barriers") if isinstance(runtime.get("barriers"), dict) else {}
        barrier = barriers.get(key) if isinstance(barriers.get(key), dict) else None
        if barrier is None:
            barrier = {
                "group_id": group_id,
                "target_id": target_id,
                "target_port": target_port,
                "expected_wire_ids": expected,
                "arrivals": {},
                "completed": False,
            }
            barriers[key] = barrier
        if barrier.get("completed"):
            return {"status": "already_completed", "packets": [], "wire_ids": expected}
        frozen = [str(value) for value in barrier.get("expected_wire_ids") or []]
        if set(frozen) != set(expected):
            raise ValueError("等待中的输入端口拓扑与冻结组不一致")
        if wire_id not in frozen:
            raise ValueError("等待中的输入端口拓扑与冻结组不一致")
        arrivals = barrier.get("arrivals") if isinstance(barrier.get("arrivals"), dict) else {}
        incoming = deepcopy(packets)
        if wire_id in arrivals and arrivals[wire_id] != incoming:
            raise ValueError("同一 Route 在同一触发来源中产生了不一致的重复输入")
        arrivals.setdefault(wire_id, incoming)
        barrier["arrivals"] = arrivals
        ready = all(item in arrivals for item in frozen)
        output_packets: list[dict[str, Any]] = []
        if ready:
            for item in frozen:
                output_packets.extend(deepcopy(arrivals[item]))
            barrier["completed"] = True
            barrier["packet_ids"] = [str(packet.get("id") or "") for packet in output_packets]
        runtime["barriers"] = barriers
        root["_port_runtime"] = runtime
        connection.execute(
            "UPDATE trigger_paths SET input_json=%s::jsonb,revision=revision+1 "
            "WHERE lineage_id=%s AND trigger_path_id=%s",
            (json.dumps(root, ensure_ascii=False), lineage_id, path_id),
        )
        return {
            "status": "completed" if ready else "waiting",
            "packets": output_packets,
            "wire_ids": frozen,
            "all_empty": ready and not output_packets,
        }


def begin_event(lineage_id: str, source_id: str, event: Mapping[str, Any], *, cause_kind: str, cause_id: str) -> str:
    event = deepcopy(dict(event))
    event.setdefault("payload", {})
    event["payload"].pop("trigger_path_id", None)
    event["payload"].pop("trigger_step_id", None)
    at = str(event["occurred_at"])
    identity = storage.path_id(lineage_id, "event", event["id"])
    with data_store().database.transaction() as connection:
        # Delivery retries reconstruct the same occurrence. Its first accepted
        # timestamp, including its wire representation, is authoritative. SQL
        # TIMESTAMPTZ formatting may change +00:00 to Z or expand milliseconds;
        # using it here would turn identical input into a conflicting delivery.
        existing = connection.execute("SELECT input_json FROM trigger_paths WHERE trigger_path_id=%s",
                                      (identity,)).fetchone()
        if existing:
            accepted = located_record(existing["input_json"])
            at = event["occurred_at"] = accepted["occurred_at"]
            accepted_payload = accepted.get("payload") if isinstance(accepted.get("payload"), dict) else {}
            payload = event["payload"] if isinstance(event.get("payload"), dict) else {}
            for field in _TRIGGER_RUNTIME_PAYLOAD_FIELDS:
                if field in accepted_payload:
                    payload[field] = deepcopy(accepted_payload[field])
                else:
                    payload.pop(field, None)
            event["payload"] = payload
            if "_port_runtime" in accepted:
                event["_port_runtime"] = deepcopy(accepted["_port_runtime"])
            else:
                event.pop("_port_runtime", None)
        else:
            accepted = None
        identity = storage.begin(connection, lineage_id=lineage_id, root_kind="event", occurrence_id=event["id"],
                                 root_node_id=source_id, cause_kind=cause_kind, cause_id=cause_id, occurred_at=at, input=event)
        payload = dict(event.get("payload") or {})
        payload.setdefault("trigger_origin_path_id", identity)
        payload["trigger_path_id"] = identity
        event["payload"] = payload
        if accepted is None or event != accepted:
            connection.execute(
                "UPDATE trigger_paths SET input_json=%s::jsonb,revision=revision+1 WHERE trigger_path_id=%s",
                (json.dumps(event, ensure_ascii=False), identity),
            )
        storage.admit_step(connection, trigger_path_id=identity, node_id=source_id, kind="event",
                           activation_key=event["id"], created_at=at)
        return identity


def event_settled(
    identity: str, source_id: str, occurrence_id: str, *, error: str = "",
    deliveries: list[dict[str, Any]] | None = None, all_dropped: bool = False,
) -> None:
    with data_store().database.transaction() as connection:
        # A persisted delivery still owns transport recovery. Accepting its
        # Event is final, while the delivery step remains waiting.
        waiting = connection.execute(
            "SELECT 1 FROM trigger_path_steps WHERE trigger_path_id=%s "
            "AND kind<>'event' AND status IN ('pending','waiting','running') LIMIT 1", (identity,),
        ).fetchone()
        step = storage.step_id(identity, "event", source_id, occurrence_id)
        settled = connection.execute("SELECT status FROM trigger_path_steps WHERE step_id=%s", (step,)).fetchone()
        if settled and settled["status"] in storage.STEP_TERMINAL:
            _settle(connection, identity)
            return
        result = {"error": error} if error else {}
        if deliveries:
            result["deliveries"] = deliveries
        status = "completed"
        if error and not waiting:
            status = "failed"
        elif all_dropped:
            status = "skipped"
        storage.transition_step(connection, step, status=status, at=now(), result=result)
        _settle(connection, identity)


def _input_outcomes(connection, executions):
    outcomes = input_continuations.outcomes(connection, executions)
    failed = {value["execution_id"] for value in outcomes.values() if value["status"] == "failed"}
    if failed:
        # A provider has ended its turn, but the Resident still has to decide
        # whether to reserve another. Keep the path active across that gap.
        rows = connection.execute(
            f"SELECT i.execution_id,s.state,s.updated_at FROM {transaction_facts.continuable_turns()} t "
            f"JOIN {transaction_facts.input_facts()} i ON t.operation_id='provider_turn_ended:' || i.execution_id "
            "JOIN conversation_input_states s ON s.resident_id=t.agent_id AND s.message_id=i.message_id "
            "WHERE i.role='primary' AND s.state IN ('queued','running','cancelled') AND i.execution_id=ANY(%s) "
            f"AND NOT EXISTS (SELECT 1 FROM {transaction_facts.input_facts()} n JOIN {transaction_facts.retry_facts()} r "
            "ON r.operation_id IN ('input_retry:' || n.execution_id, 'input_retry_member:' || n.execution_id || ':' || n.message_id) "
            "WHERE n.message_id=i.message_id AND r.predecessor=i.execution_id)",
            (list(failed),),
        ).fetchall()
        states = {row["execution_id"]: row for row in rows}
        for value in outcomes.values():
            state = states.get(value["execution_id"])
            if state:
                cancelled = state["state"] == "cancelled"
                value.update(status="cancelled" if cancelled else "running",
                             finished_at=state["updated_at"] if cancelled else None)
    return outcomes


def _settle(connection: Any, identity: str) -> str:
    path = storage._lock(connection, identity)
    if path["status"] != "active":
        return path["status"]
    executions = connection.execute(
        f"SELECT s.step_id,s.status AS step_status,e.execution_id,e.status,e.finished_at FROM {transaction_facts.execution_facts()} e "
        "JOIN trigger_path_execution_links l USING(execution_id) JOIN trigger_path_steps s USING(step_id) "
        "WHERE s.trigger_path_id=%s", (identity,),
    ).fetchall()
    missing = connection.execute(
        "SELECT DISTINCT s.step_id,s.node_id,s.input_message_id,s.status AS step_status FROM trigger_path_steps s "
        "JOIN trigger_path_execution_links l USING(step_id) "
        f"LEFT JOIN {transaction_facts.execution_facts()} e USING(execution_id) "
        "WHERE s.trigger_path_id=%s AND e.execution_id IS NULL", (identity,),
    ).fetchall()
    outcomes = _input_outcomes(connection, executions)
    receipts = input_receipts(missing)
    steps = {}
    for link in executions:
        if link["step_status"] not in storage.STEP_TERMINAL:
            steps.setdefault(link["step_id"], []).append(outcomes[link["execution_id"]])
    for row in missing:
        if row["step_status"] in storage.STEP_TERMINAL:
            continue
        receipt = receipts.get(row["step_id"], {})
        steps.setdefault(row["step_id"], []).append({"status": receipt.get("state"), "finished_at": instant(receipt.get("updated_at"))})
    for step_id, turns in steps.items():
        states = {turn["status"] for turn in turns}
        if states <= TERMINAL:
            status = "failed" if "failed" in states else "cancelled" if "cancelled" in states else "completed"
            finished = max((iso_time(turn["finished_at"]) for turn in turns if turn["finished_at"]), default=now())
            storage.transition_step(connection, step_id, status=status, at=finished, input_status=status)
    status = storage.finish(connection, identity, at=now(),
                            execution_statuses={key: row["status"] for key, row in outcomes.items()},
                            execution_finished_at={key: row["finished_at"] for key, row in outcomes.items()},
                            input_states=receipts)
    if status == "failed":
        from ..invariant_locks import defer_until_state_unlock
        data_store().database.after_commit(lambda: defer_until_state_unlock(lambda: failure_notification_port.notify_failed_path(identity)))
    return status


def input_receipts(steps: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Read durable input receipts without requiring retained execution history."""
    from ..resident.conversation_stream import get_repository
    steps = list(steps)
    states = get_repository().input_states_by_id([(s["node_id"], s["input_message_id"]) for s in steps]) if steps else {}
    return {s["step_id"]: states.get((s["node_id"], s["input_message_id"]), {}) for s in steps}


def settle(identity: str) -> bool:
    with data_store().database.transaction() as connection:
        row = storage._lock(connection, identity)
        return row["status"] == "active" and _settle(connection, identity) in TERMINAL


def prune_finished(*, now: datetime | None = None, time_budget_seconds: float = 2.0) -> int:
    """Delete paths finished more than RETENTION_DAYS ago, in small transactions.

    Housekeeping calls this repeatedly; a backlog drains over several rounds.
    """
    before = (now or datetime.now(timezone.utc)) - timedelta(days=RETENTION_DAYS)
    deadline = time.monotonic() + time_budget_seconds
    database = data_store().database
    with database.read() as connection:
        lineage_ids = storage.finished_lineage_ids(connection)
    removed = 0
    for lineage_id in lineage_ids:
        while time.monotonic() < deadline:
            with database.transaction() as connection:
                count = storage.prune_finished(connection, lineage_id=lineage_id, before=before, limit=PRUNE_BATCH_SIZE)
            removed += count
            if count < PRUNE_BATCH_SIZE:
                break
        if time.monotonic() >= deadline:
            break
    return removed


def event_input(lineage_id: str, event_id: str) -> dict[str, Any] | None:
    """The original Event behind an operational failure, within its Lineage."""
    occurrence = event_occurrence(lineage_id, event_id)
    return occurrence["input"] if occurrence else None


def event_occurrence(lineage_id: str, event_id: str) -> dict[str, Any] | None:
    """The accepted fact and its bounded propagation status, without reobserving it."""
    with data_store().database.read() as connection:
        row = connection.execute("SELECT trigger_path_id,root_node_id,status,input_json FROM trigger_paths WHERE lineage_id=%s "
                                 "AND root_kind='event' AND occurrence_id=%s LIMIT 1", (lineage_id, event_id)).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["input"] = located_record(result.pop("input_json"))
    return result


def get(lineage_id: str, identity: str) -> dict[str, Any] | None:
    with data_store().database.transaction() as connection:
        row = connection.execute("SELECT lineage_id FROM trigger_paths WHERE trigger_path_id=%s", (identity,)).fetchone()
        if row is None or row["lineage_id"] != lineage_id:
            return None
        result = storage.read(connection, identity)
        result["executions"] = [decode_times(row, {"created_at", "started_at", "finished_at"}) for row in connection.execute(
            f"SELECT DISTINCT e.execution_id,e.agent_id,e.status,e.created_at,e.started_at,e.finished_at,e.final_message_id "
            f"FROM {transaction_facts.execution_facts()} e JOIN trigger_path_execution_links l USING(execution_id) "
            "JOIN trigger_path_steps s USING(step_id) WHERE s.trigger_path_id=%s", (identity,),
        ).fetchall()]
        return result



def find_event_paths(lineage_id: str, payload: Mapping[str, str], *, limit: int = 10) -> list[dict[str, Any]]:
    """Recent propagation attempts for an exact event payload, including failed effects."""
    if not payload:
        raise ValueError("An event payload selector is required")
    with data_store().database.read() as connection:
        rows = connection.execute(
            "SELECT trigger_path_id,status,occurred_at,finished_at FROM trigger_paths "
            "WHERE lineage_id=%s AND input_json->'payload' @> %s::jsonb "
            "ORDER BY occurred_at DESC,trigger_path_id DESC LIMIT %s",
            (lineage_id, json.dumps(dict(payload)), max(1, min(limit, 50))),
        ).fetchall()
        results = [decode_times(row, {"occurred_at", "finished_at"}) for row in rows]
        for item in results:
            steps = connection.execute(
                "SELECT step_id,node_id,status,result_json FROM trigger_path_steps "
                "WHERE trigger_path_id=%s ORDER BY finished_at DESC", (item["trigger_path_id"],),
            ).fetchall()
            links = connection.execute(
                f"SELECT l.step_id,e.execution_id,e.status,e.finished_at FROM trigger_path_execution_links l "
                f"JOIN {transaction_facts.execution_facts()} e USING(execution_id) JOIN trigger_path_steps s USING(step_id) "
                "WHERE s.trigger_path_id=%s", (item["trigger_path_id"],),
            ).fetchall()
            outcomes = _input_outcomes(connection, links)
            failed = {r["step_id"] for r in links if outcomes[r["execution_id"]]["status"] in {"failed", "cancelled"}}
            item["failures"] = [{"node_id": r["node_id"], "result": located_record(r["result_json"] or {})}
                                for r in steps if r["status"] in {"failed", "cancelled"} or r["step_id"] in failed]
    return results


def latest_family_attempts(lineage_id, facade_id, message_ids):
    """The latest route attempt per input, with failures from the same path."""
    if not message_ids:
        return {}
    with data_store().database.snapshot() as connection:
        rows = connection.execute("""
            SELECT wanted.mid,attempt.trigger_path_id,attempt.occurred_at,attempt.status
            FROM unnest(%s::text[]) wanted(mid) CROSS JOIN LATERAL (
                SELECT trigger_path_id,occurred_at,status FROM trigger_paths p WHERE lineage_id=%s
                  AND (p.input_json->'payload' @> jsonb_build_object('resident_id',%s::text,'message_id',wanted.mid)
                    OR p.input_json->'payload' @> jsonb_build_object('input_business_ref',%s::text||wanted.mid))
                ORDER BY occurred_at DESC, trigger_path_id DESC LIMIT 1
            ) attempt""", (list(message_ids), lineage_id, facade_id, f"family-route/{facade_id}/message/")).fetchall()
        attempts = {r["mid"]: {**decode_times(r, {"occurred_at"}), "failures": []} for r in rows}
        failed_paths = {a["trigger_path_id"]: a for a in attempts.values() if a["status"] in {"failed","cancelled"}}
        if failed_paths:
            steps = connection.execute("""SELECT trigger_path_id,step_id,node_id,status,result_json
                FROM trigger_path_steps WHERE trigger_path_id=ANY(%s) ORDER BY finished_at DESC""",
                (list(failed_paths),)).fetchall()
            links = connection.execute(f"""SELECT l.step_id,e.execution_id,e.status,e.finished_at
                FROM trigger_path_execution_links l JOIN {transaction_facts.execution_facts()} e USING(execution_id)
                JOIN trigger_path_steps s USING(step_id) WHERE s.trigger_path_id=ANY(%s)""",
                (list(failed_paths),)).fetchall()
            outcomes = _input_outcomes(connection, links)
            failed = {r["step_id"] for r in links if outcomes[r["execution_id"]]["status"] in {"failed","cancelled"}}
            for step in steps:
                if step["status"] in {"failed","cancelled"} or step["step_id"] in failed:
                    failed_paths[step["trigger_path_id"]]["failures"].append({
                        "node_id": step["node_id"], "result": located_record(step["result_json"] or {}),
                    })
        return attempts


def family_review_progress(lineage_id, family_id, facade_id, message_ids):
    """Read the latest route attempt for each unresolved input, including script-driven reviews."""
    from ..family.storage import routing_nodes

    if not message_ids:
        return {}
    with data_store().database.read() as connection:
        rows = connection.execute(
            "SELECT inputs.mid, step.result_json->'outputs'->>'state' AS review_state, "
            "step.result_json->'outputs'->>'steward_message_id' AS steward_message_id "
            "FROM unnest(%s::text[]) inputs(mid) CROSS JOIN LATERAL ("
            "SELECT p.trigger_path_id FROM trigger_paths p WHERE p.lineage_id=%s AND ("
            "p.input_json->'payload' @> jsonb_build_object('resident_id', %s::text, 'message_id', inputs.mid) OR "
            "p.input_json->'payload' @> jsonb_build_object('input_business_ref', %s::text || inputs.mid)) "
            "ORDER BY p.occurred_at DESC,p.trigger_path_id DESC LIMIT 1) attempt "
            "JOIN trigger_path_steps step ON step.trigger_path_id=attempt.trigger_path_id "
            "WHERE step.node_id=ANY(%s::text[]) AND step.kind='effect' AND step.status='completed' "
            "AND COALESCE(step.result_json->'outputs'->>'steward_message_id', '') <> ''",
            (list(message_ids), lineage_id, facade_id, f"family-route/{facade_id}/message/",
             sorted(routing_nodes(connection, family_id))),
        ).fetchall()
    states = {"waiting_for_steward": "scope_review"}
    return {row["mid"]: {"state": states[row["review_state"]]} for row in rows if row["review_state"] in states}


def list_paths(lineage_id: str, *, limit: int = 50, offset: int = 0, resident_id: str = "") -> tuple[list[dict[str, Any]], int]:
    where, params = "p.lineage_id=%s", [lineage_id]
    if resident_id:
        where += " AND EXISTS (SELECT 1 FROM trigger_path_steps s WHERE s.trigger_path_id=p.trigger_path_id AND s.kind='resident' AND s.node_id=%s)"
        params.append(resident_id)
    with data_store().database.read() as connection:
        total = connection.execute("SELECT count(*) FROM trigger_paths p WHERE " + where, tuple(params)).fetchone()[0]
        rows = connection.execute("SELECT p.* FROM trigger_paths p WHERE " + where +
                                  " ORDER BY p.occurred_at DESC,p.trigger_path_id LIMIT %s OFFSET %s",
                                  (*params, limit, offset)).fetchall()
    return [{**{key: value for key, value in decode_times(row, {"occurred_at", "finished_at"}).items() if key != "input_json"},
             "input": located_record(row["input_json"])} for row in rows], total


def admit_resident(lineage_id: str, *, resident_id: str, message_id: str, trigger_path_id: str,
                   source_wire_id: str, event: Mapping[str, Any], queued_at: str = "") -> dict[str, Any]:
    with data_store().database.transaction() as connection:
        path = storage._lock(connection, trigger_path_id)
        if path["lineage_id"] != lineage_id:
            raise ValueError("Resident handoff belongs to another Lineage")
        parent = str((event.get("payload") or {}).get("trigger_step_id") or "")
        if not parent:
            parent = storage.step_id(trigger_path_id, "event", path["root_node_id"], path["occurrence_id"])
        storage.admit_step(connection, trigger_path_id=trigger_path_id, kind="resident", node_id=resident_id,
                           activation_key=message_id, input_message_id=message_id, created_at=queued_at or now(),
                           checkpoint={"event": dict(event), "source_wire_id": source_wire_id},
                           predecessors=[(parent, source_wire_id)])
    from ..execution_client import agent_data
    execution = agent_data.latest_input_execution(resident_id, message_id)
    if execution:
        link_input(lineage_id, resident_id, message_id, execution["execution_id"])
    return resident_input(lineage_id, resident_id, message_id)


def link_input(lineage_id: str, resident_id: str, message_id: str, execution_id: str) -> bool:
    """Link each source step to the turns of its original input delivery."""
    with data_store().database.transaction() as connection:
        rows = connection.execute("SELECT s.step_id,s.trigger_path_id,s.status FROM trigger_path_steps s "
                                  "JOIN trigger_paths p USING(trigger_path_id) "
                                  "WHERE p.lineage_id=%s AND s.node_id=%s AND s.input_message_id=%s",
                                  (lineage_id, resident_id, message_id)).fetchall()
        execution = connection.execute(f"SELECT agent_id,COALESCE(started_at,created_at) AS accepted_at FROM {transaction_facts.execution_facts()} e WHERE execution_id=%s", (execution_id,)).fetchone()
        if rows and (execution is None or execution["agent_id"] != resident_id):
            raise ValueError("Resident handoff must reference its own durable Execution")
        for row in rows:
            from management_portal.execution.agent_data import data_input_retries as input_retries
            chain = input_continuations.provider_chain(connection, execution_id, resident_id=resident_id, message_id=message_id)
            # An explicit retry is a fresh delivery, even when one of its
            # own turns subsequently continues. A late source owns the first delivery.
            seen = set()
            while True:
                if chain[0] in seen:
                    raise ValueError("Cyclic input delivery ancestry")
                seen.add(chain[0])
                original = input_retries.original_execution(connection, execution_id=chain[0],
                    resident_id=resident_id, message_id=message_id)
                if original == chain[0]:
                    break
                chain = input_continuations.provider_chain(connection, original,
                    resident_id=resident_id, message_id=message_id)
            for turn in chain:
                storage.link_execution(connection, row["step_id"], turn)
            if row["status"] not in storage.STEP_TERMINAL:
                storage.transition_step(connection, row["step_id"], status="running", at=iso_time(execution["accepted_at"]))
            _settle(connection, row["trigger_path_id"])
        return bool(rows)


def resident_inputs(lineage_id: str, *, paths: Iterable[str] = (), resident_id: str = "", message_id: str = "",
                    pending: bool = False, finished_since: datetime | None = None) -> list[dict[str, Any]]:
    """Read the Resident leaves, joining Execution facts instead of copying them.

    ``finished_since`` leaves out Runs that finished before it.
    """
    clauses = ["p.lineage_id=%s", "s.kind='resident'"]; params: list[Any] = [lineage_id]
    if pending:
        clauses.append("NOT s.checkpoint_json ? 'recovery_blocked'")
        # Only a handoff still open, or accepted by an Execution not over yet,
        # can be pending; the status rule below decides among these few.
        clauses.append("s.step_id IN (SELECT step_id FROM trigger_path_steps WHERE status IN ('pending','running','waiting') "
                       "AND NOT checkpoint_json ? 'recovery_blocked' UNION SELECT l.step_id "
                       f"FROM {transaction_facts.execution_facts()} e JOIN trigger_path_execution_links l USING(execution_id) "
                       "WHERE e.status IN ('preparing','queued','running') UNION SELECT l.step_id "
                       f"FROM {transaction_facts.continuable_turns()} t JOIN trigger_path_execution_links l ON t.operation_id='provider_turn_ended:' || l.execution_id "
                       "JOIN trigger_path_steps leaf USING(step_id) JOIN trigger_paths run USING(trigger_path_id) "
                       "WHERE run.status='active' UNION SELECT l.step_id "
                       "FROM trigger_path_execution_links l JOIN trigger_path_steps leaf USING(step_id) "
                       f"JOIN {transaction_facts.handoff_facts()} o "
                       "ON o.operation_id='execution_handoff:' || l.execution_id "
                       "JOIN trigger_paths run USING(trigger_path_id) WHERE run.lineage_id=%s AND run.status='active')")
        params.append(lineage_id)
    if finished_since is not None:
        # A finished Run's handoffs finished by its finished_at, unless the Run
        # was cancelled while an Execution it had accepted went on.
        clauses.append("s.trigger_path_id IN (SELECT trigger_path_id FROM trigger_paths WHERE lineage_id=%s "
                       "AND status='active' UNION SELECT trigger_path_id FROM trigger_paths WHERE lineage_id=%s "
                       "AND status<>'active' AND finished_at>=%s UNION SELECT run.trigger_path_id FROM trigger_paths run "
                       "WHERE run.lineage_id=%s AND run.status='cancelled' AND EXISTS (SELECT 1 FROM trigger_path_steps linked "
                       "JOIN trigger_path_execution_links l USING(step_id) "
                       f"JOIN {transaction_facts.execution_facts()} e USING(execution_id) "
                       "WHERE linked.trigger_path_id=run.trigger_path_id AND e.finished_at>=%s))")
        params.extend((lineage_id, lineage_id, finished_since, lineage_id, finished_since))
    wanted = tuple(paths)
    if wanted:
        clauses.append("s.trigger_path_id=ANY(%s)"); params.append(list(wanted))
    for column, value in (("node_id", resident_id), ("input_message_id", message_id)):
        if value:
            clauses.append("s." + column + "=%s"); params.append(value)
    with data_store().database.read_current() as connection:
        # Lineages differ in size a hundredfold. A cached generic plan assumes
        # an average one and walks a large Lineage's paths for the few candidates.
        rows = connection.execute("SELECT s.*,p.input_json FROM trigger_path_steps s JOIN trigger_paths p USING(trigger_path_id) "
                                  "WHERE " + " AND ".join(clauses) + " ORDER BY s.created_at,s.step_id", tuple(params),
                                  prepare=False if pending or finished_since is not None else None).fetchall()
        if not rows:
            return []
        edges = connection.execute("SELECT target_step_id,wire_id FROM trigger_path_step_edges WHERE target_step_id=ANY(%s)",
                                   ([r["step_id"] for r in rows],)).fetchall()
        links = connection.execute(f"SELECT l.step_id,e.execution_id,e.status,e.started_at,e.finished_at,e.final_message_id "
                                   f"FROM trigger_path_execution_links l JOIN {transaction_facts.execution_facts()} e USING(execution_id) "
                                   "WHERE l.step_id=ANY(%s)", ([r["step_id"] for r in rows],)).fetchall()
        outcomes = _input_outcomes(connection, links)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for link in links:
        grouped.setdefault(link["step_id"], []).append(dict(link))
    wires: dict[str, str] = {}
    for edge in edges:
        wires.setdefault(edge["target_step_id"], edge["wire_id"])
    results = []
    for row in rows:
        executions = grouped.get(row["step_id"], [])
        states = [outcomes[e["execution_id"]]["status"] for e in executions]
        status = row["status"]
        if executions:
            status = "failed" if "failed" in states else "cancelled" if "cancelled" in states else (
                "completed" if all(s == "completed" for s in states) else "running" if "running" in states else "queued")
        elif status in {"pending", "waiting"}:
            status = "queued"
        if pending and status in TERMINAL:
            continue
        checkpoint = located_record(row["checkpoint_json"])
        item = {"step_id": row["step_id"], "trigger_path_id": row["trigger_path_id"], "resident_id": row["node_id"],
                "message_id": row["input_message_id"], "event": checkpoint.get("event") or located_record(row["input_json"]),
                "source_wire_id": wires.get(row["step_id"], ""), "status": status, "queued_at": iso_time(row["created_at"]),
                "completed_at": iso_time(max((outcomes[e["execution_id"]]["finished_at"] for e in executions
                                               if outcomes[e["execution_id"]]["finished_at"] is not None),
                                              default=row["finished_at"])) or "",
                "executions": [decode_times(e, {"started_at", "finished_at"}) for e in executions]}
        if status not in TERMINAL:
            item["completed_at"] = ""
        if len(executions) == 1:
            item["execution_id"] = executions[0]["execution_id"]
        if checkpoint.get("recovery_blocked"):
            item["recovery_blocked"] = checkpoint["recovery_blocked"]
        results.append(item)
    return results


def block_unrecoverable_inputs(lineage_id: str, inputs: list[dict[str, Any]]) -> int:
    from ..lineage.recovery_policy import permanent_error
    count = 0
    for item in inputs:
        error = permanent_error(item.get("event") or {})
        if not error:
            continue
        with data_store().database.transaction() as c:
            path = storage._lock(c, item["trigger_path_id"])
            if path["lineage_id"] != lineage_id or path["status"] != "active":
                continue
            row = c.execute("SELECT checkpoint_json,input_message_id,status FROM trigger_path_steps WHERE step_id=%s AND trigger_path_id=%s", (item["step_id"], item["trigger_path_id"])).fetchone()
            if not row or row["status"] in TERMINAL or row["input_message_id"] != item["message_id"]:
                continue
            checkpoint = located_record(row["checkpoint_json"])
            current_event = checkpoint.get("event") or located_record(path["input_json"])
            if current_event != item["event"] or checkpoint.get("recovery_blocked"):
                continue
            checkpoint["recovery_blocked"] = {"error": error, "at": now(), "requires_reissue": True}
            c.execute("UPDATE trigger_path_steps SET checkpoint_json=%s WHERE step_id=%s", (storage.encode(checkpoint), item["step_id"]))
            storage._touch(c, item["trigger_path_id"])
            count += 1
    return count


def resident_input(lineage_id: str, resident_id: str, message_id: str) -> dict[str, Any] | None:
    rows = resident_inputs(lineage_id, resident_id=resident_id, message_id=message_id)
    return rows[0] if rows else None


def operator_input_owner(lineage_id: str, resident_id: str, message_id: str) -> str | None:
    """Find the logical Operator that durably admitted this exact executor input.

    An Operator asks its executor through a handoff edge named after itself.
    Its ordinary downstream deliveries instead use a route wire ID. Ownership
    survives a popped pending delivery and edits to the current definition.
    """
    with data_store().database.read_current() as connection:
        rows = connection.execute(
            "SELECT DISTINCT parent.node_id AS operator_id FROM trigger_path_steps leaf "
            "JOIN trigger_paths path ON path.trigger_path_id=leaf.trigger_path_id "
            "JOIN trigger_path_step_edges edge ON edge.target_step_id=leaf.step_id "
            "AND edge.trigger_path_id=leaf.trigger_path_id "
            "JOIN trigger_path_steps parent ON parent.step_id=edge.source_step_id "
            "AND parent.trigger_path_id=edge.trigger_path_id "
            "WHERE path.lineage_id=%s AND leaf.kind='resident' AND leaf.node_id=%s "
            "AND leaf.input_message_id=%s AND parent.kind='operator' "
            "AND edge.wire_id=parent.node_id LIMIT 2",
            (lineage_id, resident_id, message_id),
        ).fetchall()
    if len(rows) > 1:
        raise ValueError("Resident input belongs to more than one port barrier")
    return str(rows[0]["operator_id"]) if rows else None


def settle_input(lineage_id: str, resident_id: str, message_id: str, *, status: str, at: str,
                 execution_id: str = "") -> list[dict[str, Any]]:
    if not execution_id:
        from ..execution_client import agent_data
        execution = agent_data.latest_input_execution(resident_id, message_id)
        execution_id = str((execution or {}).get("execution_id") or "")
    if execution_id:
        link_input(lineage_id, resident_id, message_id, execution_id)
    rows = resident_inputs(lineage_id, resident_id=resident_id, message_id=message_id)
    from ..resident.conversation_stream import get_repository
    try:
        receipt = get_repository().input_state(resident_id, message_id)
    except KeyError:
        receipt = {}
    with data_store().database.transaction() as connection:
        for row in rows:
            if not row["executions"]:
                if status == "completed" and receipt.get("state") != "completed":
                    raise ValueError("Successful Resident work requires a terminal input receipt or Execution")
                storage.transition_step(connection, row["step_id"], status=status,
                                        at=receipt.get("updated_at") if receipt.get("state") == status else at,
                                        input_status=str(receipt.get("state") or ""))
            _settle(connection, row["trigger_path_id"])
    return resident_inputs(lineage_id, resident_id=resident_id, message_id=message_id)


def effect_started(lineage_id: str, activation_key: str, record: Mapping[str, Any]) -> tuple[str, str]:
    with data_store().database.transaction() as connection:
        identity = str(record.get("trigger_path_id") or "")
        at = str(record["started_at"])
        if not identity:
            identity = storage.begin(connection, lineage_id=lineage_id, root_kind="effect", occurrence_id=activation_key,
                                     root_node_id=record["effect_id"], cause_kind="instruction" if record.get("instruction_id") else "external",
                                     cause_id=str(record.get("instruction_id") or activation_key), occurred_at=at, input={})
        path = storage._lock(connection, identity)
        predecessors = []
        parent = str(record.get("trigger_step_id") or "")
        if not parent and path["root_kind"] == "event":
            parent = storage.step_id(identity, "event", path["root_node_id"], path["occurrence_id"])
        if parent:
            predecessors.append((parent, str(record.get("source_wire_id") or "")))
        step = storage.admit_step(connection, trigger_path_id=identity, kind="effect", node_id=record["effect_id"],
                                  activation_key=activation_key, created_at=at, predecessors=predecessors)
        storage.transition_step(connection, step, status="running", at=at)
        return identity, step


def operator_started(lineage_id: str, node_id: str, event: Mapping[str, Any]) -> str:
    identity = event["payload"]["trigger_path_id"]
    with data_store().database.transaction() as connection:
        path = storage._lock(connection, identity)
        if path["lineage_id"] != lineage_id:
            raise ValueError("Operator belongs to another Lineage")
        parent = event["payload"].get("trigger_step_id") or storage.step_id(identity, "event", path["root_node_id"], path["occurrence_id"])
        step = storage.admit_step(connection, trigger_path_id=identity, kind="operator", node_id=node_id,
                                  activation_key=event["id"], created_at=event["occurred_at"], predecessors=[(parent, "")])
        return step


def operator_settled(step: str, *, status: str, result: Mapping[str, Any] | None = None) -> None:
    with data_store().database.transaction() as connection:
        storage.transition_step(connection, step, status=status, at=now(), result=result)


def effect_finished(lineage_id: str, activation_key: str) -> dict[str, Any] | None:
    with data_store().database.read_current() as connection:
        row = connection.execute("SELECT s.* FROM trigger_path_steps s JOIN trigger_paths p USING(trigger_path_id) "
                                 "WHERE p.lineage_id=%s AND s.kind='effect' AND s.activation_key=%s "
                                 f"AND s.status IN {TERMINAL_STATUS_SQL}", (lineage_id, activation_key)).fetchone()
    if row is None:
        return None
    result = located_record(row["result_json"])
    return {**result, "effect_id": row["node_id"], "trigger_path_id": row["trigger_path_id"],
            "trigger_step_id": row["step_id"],
            "status": result.get("termination_reason") or ("succeeded" if row["status"] == "completed" else row["status"]),
            "started_at": iso_time(row["started_at"]), "finished_at": iso_time(row["finished_at"])}


def effect_settled(lineage_id: str, activation_key: str, record: Mapping[str, Any]) -> bool:
    with data_store().database.transaction() as connection:
        row = connection.execute("SELECT s.step_id,s.trigger_path_id FROM trigger_path_steps s JOIN trigger_paths p USING(trigger_path_id) "
                                 "WHERE p.lineage_id=%s AND s.kind='effect' AND s.activation_key=%s", (lineage_id, activation_key)).fetchone()
        if row is None:
            raise ValueError("Effect completion requires its admitted activation")
        result = {key: deepcopy(record[key]) for key in ("outputs", "explicit_output", "failure", "disposition", "calls") if key in record}
        if record["status"] == "timed_out":
            result["termination_reason"] = "timed_out"
        storage.transition_step(connection, row["step_id"], status={"succeeded": "completed", "timed_out": "failed"}.get(record["status"], record["status"]),
                                at=record["finished_at"], result=result)
        _settle(connection, row["trigger_path_id"])
        return True


def settle_disposed_delivery(lineage_id: str, activation_key: str) -> None:
    """Finish only the queued graph delivery of a manually disposed Effect.

    Edges retain the occurrence's wire and predecessor after its queue/journal
    have gone, so the same operation also repairs an older disposition. A wire
    name alone is insufficient: other events and branches must stay untouched.
    """
    from management_portal.hatg.contracts import InstructionError

    with data_store().database.transaction() as connection:
        effect = connection.execute(
            "SELECT s.* FROM trigger_path_steps s JOIN trigger_paths p USING(trigger_path_id) "
            "WHERE p.lineage_id=%s AND s.kind='effect' AND s.activation_key=%s",
            (lineage_id, activation_key),
        ).fetchone()
        if effect is None:
            raise ValueError("Effect disposition requires its admitted activation")
        identity = effect["trigger_path_id"]
        path = storage._lock(connection, identity)
        # Queued deliveries are rooted at the original Event even when an
        # intermediate operator becomes the Effect's immediate predecessor.
        event_root = (storage.step_id(identity, "event", path["root_node_id"], path["occurrence_id"])
                      if path["root_kind"] == "event" else "")
        disposition = located_record(effect["result_json"]).get("disposition") or {}
        status = {"succeeded": "completed", "failed": "failed"}.get(disposition.get("status"))
        if not status or effect["status"] != status:
            raise InstructionError("instruction.conflict", "Effect 尚无人工处置终态")
        deliveries = connection.execute(
            "SELECT DISTINCT d.* FROM trigger_path_steps d "
            "JOIN trigger_path_step_edges e ON e.trigger_path_id=d.trigger_path_id "
            "AND e.target_step_id=%s AND e.wire_id=d.node_id "
            "WHERE d.trigger_path_id=%s AND d.kind='operator' AND e.wire_id<>'' "
            "AND (e.source_step_id=d.step_id OR EXISTS ("
            "SELECT 1 FROM trigger_path_step_edges p WHERE p.trigger_path_id=d.trigger_path_id "
            "AND p.target_step_id=d.step_id AND p.wire_id=e.wire_id "
            "AND (p.source_step_id=e.source_step_id OR p.source_step_id=%s)))",
            (effect["step_id"], identity, event_root),
        ).fetchall()
        if len(deliveries) > 1:
            raise InstructionError("instruction.conflict", "Effect 对应多个连线投递步骤，无法确认本次处置目标")
        if deliveries and deliveries[0]["status"] not in storage.STEP_TERMINAL:
            delivery = deliveries[0]
            if delivery["status"] != "waiting":
                raise InstructionError("instruction.conflict", "Effect 对应连线投递步骤仍在执行")
            storage.transition_step(
                connection, delivery["step_id"], status=status, at=now(),
                result={**located_record(delivery["result_json"]), "disposition": disposition},
            )
        _settle(connection, identity)


def dispose_open_steps(lineage_id: str, identity: str, disposition: Mapping[str, Any]) -> str:
    """Fail the path's remaining open steps under an admin disposition, then settle it."""
    with data_store().database.transaction() as connection:
        path = storage._lock(connection, identity)
        if path["lineage_id"] != lineage_id:
            raise ValueError("Trigger Path belongs to another Lineage")
        if path["status"] != "active":
            return path["status"]
        for step in connection.execute("SELECT step_id,result_json FROM trigger_path_steps WHERE trigger_path_id=%s "
                                       "AND status IN ('pending','running','waiting')", (identity,)).fetchall():
            storage.transition_step(connection, step["step_id"], status="failed", at=disposition["occurred_at"],
                                    result={**located_record(step["result_json"]), "disposition": dict(disposition)})
        return _settle(connection, identity)


def delivery_waiting(lineage_id: str, wire_id: str, delivery: Mapping[str, Any]) -> None:
    event = delivery["event"]
    identity = (event.get("payload") or {})["trigger_path_id"]
    with data_store().database.transaction() as connection:
        path = storage._lock(connection, identity)
        if path["lineage_id"] != lineage_id:
            raise ValueError("Delivery belongs to another Lineage")
        parent = storage.step_id(identity, "event", path["root_node_id"], path["occurrence_id"])
        step = storage.admit_step(connection, trigger_path_id=identity, node_id=wire_id, kind="operator",
                                  activation_key=str(delivery["cursor"]), created_at=delivery["queued_at"],
                                  predecessors=[(parent, wire_id)])
        storage.transition_step(connection, step, status="waiting", at=delivery["queued_at"])


def delivery_settled(lineage_id: str, wire_id: str, delivery: Mapping[str, Any], *, status: str = "completed", error: str = "") -> None:
    identity = (delivery["event"].get("payload") or {})["trigger_path_id"]
    with data_store().database.transaction() as connection:
        storage.transition_step(connection, storage.step_id(identity, "operator", wire_id, str(delivery["cursor"])),
                                status=status, at=now(), result={"error": error} if error else None)
        _settle(connection, identity)
