"""Bounded graph activations and references to independent Agent executions.

Graph work is stored once, in typed path/step relations. Resident status and
output are read from Agent storage; accepting a Resident input ends propagation.
Finished paths are the durable trace of Lineage runs and are never deleted.
"""
from __future__ import annotations

import json
import hashlib
from management_common.clock import utc_now_iso_millis as now
from management_common.terminal_status import TERMINAL_STATUS_SQL
from management_common.database.time import instant, iso_time
from management_common.location_records import located_record
from copy import deepcopy
from typing import Any, Iterable, Mapping

from . import path_storage as storage

TERMINAL = storage.TERMINAL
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
        raise MissingTerminalExecution("Resident completion requires its terminal Agent Execution")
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
    with data_store().database.transaction() as connection:
        # Members of one execution share an output event, even if they recover
        # concurrently with different message IDs. Keep the first envelope.
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                           (storage.encode(["resident-output", lineage_id, event.id]),))
        row = connection.execute(
            "SELECT p.input_json,p.status,w.checkpoint_json->>'dispatch_done' AS dispatched "
            "FROM trigger_paths p LEFT JOIN trigger_path_work w USING(trigger_path_id) "
            "WHERE p.lineage_id=%s AND p.root_kind='event' AND p.occurrence_id=%s",
            (lineage_id, event.id),
        ).fetchone()
        if row:
            if row["status"] != "active" or row["dispatched"] == "true":
                return None
            return lineage_primitives.normalize_event(located_record(row["input_json"]))
        begin_event(lineage_id, resident_id, event.to_dict(), cause_kind="execution", cause_id=cause["id"])
        return lineage_primitives.normalize_event(accepted_input(lineage_id, event.id))


def accepted_input(lineage_id: str, event_id: str) -> dict[str, Any]:
    """The Event input first accepted for this occurrence, or an empty mapping."""
    with data_store().database.transaction() as connection:
        row = connection.execute(
            "SELECT input_json FROM trigger_paths WHERE lineage_id=%s AND root_kind='event' AND occurrence_id=%s",
            (lineage_id, event_id),
        ).fetchone()
    return located_record(row["input_json"]) if row else {}


class MissingTerminalExecution(ValueError):
    """The terminal fact has no matching execution binding."""


def resident_terminal_event(lineage_id: str, event, resident_id: str, message_id: str, execution_id: str = ""):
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
        resident_id, message_id, status=status, execution_id=execution_id,
    )
    if not execution:
        raise MissingTerminalExecution("Resident completion requires its terminal Agent Execution")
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
            "WHERE s.kind='resident' AND s.node_id=%s "
            "AND s.input_message_id=%s ORDER BY (p.lineage_id=%s) DESC,s.created_at DESC,s.step_id LIMIT 1",
            (resident_id, message_id, lineage_id),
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
            """WITH changed AS (
                UPDATE trigger_path_work SET checkpoint_json=jsonb_set(checkpoint_json,'{revision}',
                    to_jsonb((checkpoint_json->>'revision')::bigint+1))
                WHERE lineage_id=%s AND trigger_path_id=%s AND NOT coalesce((checkpoint_json->>'closed')::boolean,false)
                RETURNING trigger_path_id)
            UPDATE trigger_paths p SET input_json=jsonb_set("""
            "jsonb_set(jsonb_set(input_json, '{payload,trigger_origin_id}', %s::jsonb, true), "
            "'{payload,trigger_origin_path_id}', %s::jsonb, true), "
            "'{payload,trigger_traversals}', %s::jsonb, true) "
            "FROM changed WHERE p.trigger_path_id=changed.trigger_path_id",
            (lineage_id, path_id, json.dumps(root_payload["trigger_origin_id"]), json.dumps(root_payload["trigger_origin_path_id"]),
             json.dumps(counts)),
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
    """Reset counts on open paths, leaving the event inputs of completed chains intact."""
    keys = [wire_id, traversal_group or wire_id]
    with data_store().database.transaction() as connection:
        result = connection.execute(
            """WITH active AS MATERIALIZED (
                   SELECT trigger_path_id FROM trigger_path_work
                   WHERE lineage_id=%s AND NOT coalesce((checkpoint_json->>'closed')::boolean,false)
                   ORDER BY trigger_path_id FOR UPDATE
               ), changed AS (
               UPDATE trigger_paths p SET input_json=jsonb_set(p.input_json, '{payload,trigger_traversals}',
                   (p.input_json #> '{payload,trigger_traversals}') - %s::text[])
               FROM active WHERE p.trigger_path_id=active.trigger_path_id AND p.status='active'
                   AND (p.input_json #> '{payload,trigger_traversals}') ?| %s::text[]
               RETURNING p.trigger_path_id)
               UPDATE trigger_path_work w SET checkpoint_json=jsonb_set(checkpoint_json,'{revision}',
                   to_jsonb((checkpoint_json->>'revision')::bigint+1))
               FROM changed WHERE changed.trigger_path_id=w.trigger_path_id""",
            (lineage_id, keys, keys),
        )
        return result.rowcount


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
        existing = connection.execute(
            "SELECT input_json,trigger_path_id FROM trigger_paths WHERE lineage_id=%s AND root_kind='event' AND occurrence_id=%s",
            (lineage_id, event["id"]),
        ).fetchone()
        if existing:
            identity = existing["trigger_path_id"]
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
        event["payload"].setdefault("trigger_origin_path_id", identity)
        event["payload"]["trigger_path_id"] = identity
        return storage.begin(connection, lineage_id=lineage_id, root_kind="event", occurrence_id=event["id"],
                             root_node_id=source_id, cause_kind=cause_kind, cause_id=cause_id, occurred_at=at, input=event)


def event_settled(
    identity: str, source_id: str, occurrence_id: str, *, error: str = "",
    deliveries: list[dict[str, Any]] | None = None, all_dropped: bool = False,
) -> None:
    with data_store().database.transaction() as connection:
        work = storage.work_in(connection, identity)
        if not work or work["dispatch_done"]:
            return
        result = {"error": error} if error else {}
        if deliveries:
            result["deliveries"] = deliveries
        waiting = work["deliveries"] or any(step["status"] not in storage.STEP_TERMINAL
                                            for step in work["steps"].values())
        if error:
            result["dispatch_failed"] = not bool(waiting)
            if result["dispatch_failed"]:
                work["status"] = "failed"
        at = instant(now())
        if work["finished_at"]:
            at = max(at, instant(work["finished_at"]))
        work.update(result=result, dispatch_done=True, finished_at=iso_time(at))
        storage.save_work_in(connection, identity, work)


def input_receipts(steps: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Read durable input receipts without requiring retained execution history."""
    from ..resident.conversation_stream import get_repository
    steps = list(steps)
    states = get_repository().input_statuses_by_id([(s["node_id"], s["input_message_id"]) for s in steps]) if steps else {}
    return {s["step_id"]: states.get((s["node_id"], s["input_message_id"]), {}) for s in steps}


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
    from .path_observation import history
    with data_store().database.snapshot() as connection:
        view = history(connection, lineage_id, identity)
    if view is None:
        return None
    return {**view["path"], **{key: page["items"] for key, page in view.items() if key != "path"}}



def list_paths(lineage_id: str, *, limit: int = 50, cursor: str | None = None, resident_id: str = "",
               instruction_id: str = "") -> dict[str, Any]:
    from .path_observation import decode_path
    source = "trigger_paths p"
    params = []
    if resident_id:
        source = ("(SELECT DISTINCT trigger_path_id FROM trigger_path_steps WHERE kind='resident' AND node_id=%s) s "
                  "JOIN trigger_paths p USING(trigger_path_id)")
        params.append(resident_id)
    where = "p.lineage_id=%s"
    params.append(lineage_id)
    if instruction_id:
        where += " AND p.cause_kind='instruction' AND p.cause_id=%s"
        params.append(instruction_id)
    if cursor:
        timestamp, separator, identity = cursor.partition("|")
        if not separator or not timestamp or not identity:
            raise ValueError("Invalid Trigger Path cursor")
        where += " AND (p.occurred_at<=%s AND (p.occurred_at<>%s OR p.trigger_path_id>%s))"
        at = instant(timestamp)
        params.extend((at, at, identity))
    with data_store().database.read() as connection:
        rows = connection.execute("SELECT p.*,w.checkpoint_json AS work FROM " + source +
                                  " LEFT JOIN trigger_path_work w USING(trigger_path_id) WHERE " + where +
                                  " ORDER BY p.occurred_at DESC,p.trigger_path_id LIMIT %s", (*params, limit + 1)).fetchall()
    records = [decode_path(row)[0] for row in rows[:limit]]
    result = {"paths": records}
    if len(rows) > limit:
        last = records[-1]
        result["next_cursor"] = last["occurred_at"] + "|" + last["trigger_path_id"]
    return result



def _path_in_lineage(connection, identity, lineage_id):
    row = connection.execute("SELECT status FROM trigger_paths WHERE trigger_path_id=%s AND lineage_id=%s",
                             (identity, lineage_id)).fetchone()
    if not row:
        raise ValueError("Trigger Path belongs to another Lineage or does not exist")
    return row


def admit_resident(lineage_id: str, *, resident_id: str, message_id: str, trigger_path_id: str,
                   source_wire_id: str, event: Mapping[str, Any], queued_at: str = "") -> dict[str, Any]:
    with data_store().database.transaction() as connection:
        # Acquire input locks before any path lock, in the same order as the state writer.
        args = (resident_id, message_id)
        receipt_sql = "SELECT state,updated_at FROM conversation_input_states WHERE resident_id=%s AND message_id=%s"
        receipt = connection.execute(receipt_sql + " FOR UPDATE", args).fetchone()
        if receipt is None:
            _lock_missing_input(connection, resident_id, message_id)
            receipt = connection.execute(receipt_sql, args).fetchone()
        _path_in_lineage(connection, trigger_path_id, lineage_id)
        parent = str((event.get("payload") or {}).get("trigger_step_id") or "")
        queued = _delivery_for_event(storage.work_in(connection, trigger_path_id), source_wire_id, event.get("id"))
        step = storage.admit_step(connection, trigger_path_id=trigger_path_id, kind="resident", node_id=resident_id,
                                  activation_key=message_id, input_message_id=message_id, created_at=queued.get("queued_at") or queued_at or now(),
                                  checkpoint={"event": dict(event), "source_wire_id": source_wire_id},
                                  predecessors=[(parent, source_wire_id)])
        if receipt:
            _apply_input_state(connection, trigger_path_id, step, receipt["state"], receipt["updated_at"],
                               as_info=receipt["state"] == "queued" and _held_info(connection, *args))
    return resident_input(lineage_id, resident_id, message_id)


def _lock_missing_input(connection, resident_id, message_id):
    # An input can be registered before its first state row exists. Coordinate
    # that admission with a concurrent first INSERT, which a row lock cannot see.
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                       (storage.encode(["path-input", resident_id, message_id]),))


def _held_info(connection, resident_id, message_id):
    return bool(connection.execute(
        "SELECT 1 FROM resident_mailbox WHERE resident_id=%s AND message_id=%s AND place='info'",
        (resident_id, message_id),
    ).fetchone())


def _apply_input_state(connection, identity, step_id, state, at, *, as_info=False):
    if as_info:
        state = "completed"
    if state not in TERMINAL and state != "running":
        return
    work = storage.work_in(connection, identity)
    step = work["steps"].get(step_id) if work else None
    if not step or step["status"] in storage.STEP_TERMINAL or step["status"] == state:
        return
    storage.transition_step(connection, step_id, status=state, at=iso_time(instant(at)),
                            result={"disposition": {"delivery": "info"}} if as_info else None)


def input_state_changed_in(connection, resident_id, message_id, state, at, *, step_id=None):
    """Project a committed input transition into every originating graph in this transaction."""
    as_info = state == "queued" and _held_info(connection, resident_id, message_id)
    if not as_info and state not in TERMINAL and state != "running":
        return
    _lock_missing_input(connection, resident_id, message_id)
    query = ("SELECT trigger_path_id,step_id FROM trigger_path_steps "
             "WHERE kind='resident' AND node_id=%s AND input_message_id=%s")
    params = [resident_id, message_id]
    if step_id is not None:
        query += " AND step_id=%s"
        params.append(step_id)
    rows = connection.execute(query + " ORDER BY trigger_path_id,step_id", params).fetchall()
    for row in rows:
        _apply_input_state(connection, row["trigger_path_id"], row["step_id"], state, at, as_info=as_info)


def resident_inputs(lineage_id: str, *, resident_id: str, message_id: str) -> list[dict[str, Any]]:
    with data_store().database.read_current() as connection:
        rows = connection.execute(
            "SELECT s.*,p.input_json,w.checkpoint_json->'steps'->s.step_id->'checkpoint' AS checkpoint "
            "FROM trigger_path_steps s JOIN trigger_paths p USING(trigger_path_id) "
            "LEFT JOIN trigger_path_work w USING(trigger_path_id) WHERE s.kind='resident' "
            "AND s.node_id=%s AND s.input_message_id=%s AND p.lineage_id=%s ORDER BY s.created_at,s.step_id",
            (resident_id, message_id, lineage_id),
        ).fetchall()
    return [{
        "step_id": row["step_id"], "trigger_path_id": row["trigger_path_id"], "resident_id": resident_id,
        "message_id": message_id, "event": located_record(row["checkpoint"] or {}).get("event") or located_record(row["input_json"]),
        "source_wire_id": row["wire_id"] or "", "status": "queued" if row["status"] == "pending" else row["status"],
        "queued_at": iso_time(row["created_at"]), "completed_at": iso_time(row["finished_at"]) or "",
    } for row in rows]



def resident_input(lineage_id: str, resident_id: str, message_id: str) -> dict[str, Any] | None:
    rows = resident_inputs(lineage_id, resident_id=resident_id, message_id=message_id)
    return rows[0] if rows else None


def effect_started(lineage_id: str, activation_key: str, record: Mapping[str, Any]) -> tuple[str, str]:
    with data_store().database.transaction() as connection:
        identity = str(record.get("trigger_path_id") or "")
        at = str(record["started_at"])
        if not identity:
            identity = storage.begin(connection, lineage_id=lineage_id, root_kind="effect", occurrence_id=activation_key,
                                     root_node_id=record["effect_id"], cause_kind="instruction" if record.get("instruction_id") else "external",
                                     cause_id=str(record.get("instruction_id") or activation_key), occurred_at=at, input={})
        _path_in_lineage(connection, identity, lineage_id)
        wire = str(record.get("source_wire_id") or "")
        parent = str(record.get("trigger_step_id") or "")
        work = storage.work_in(connection, identity)
        matching = _delivery_for_event(work, wire, record.get("event_id"))
        step = storage.admit_step(connection, trigger_path_id=identity, kind="effect", node_id=record["effect_id"],
                                  activation_key=activation_key, created_at=matching.get("queued_at") or at,
                                  predecessors=[(parent, wire)] if parent or wire else [])
        storage.transition_step(connection, step, status="running", at=at)
        return identity, step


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
    from ..lineage.program_effect_results import record_latest_effect

    with data_store().database.transaction() as connection:
        step_id = record.get("trigger_step_id")
        effect_id = record.get("effect_id")
        if not step_id or not effect_id:
            row = connection.execute(
                "SELECT s.step_id,s.node_id FROM trigger_path_steps s JOIN trigger_paths p USING(trigger_path_id) "
                "WHERE p.lineage_id=%s AND s.kind='effect' AND s.activation_key=%s", (lineage_id, activation_key),
            ).fetchone()
            if row is None:
                raise ValueError("Effect completion requires its admitted activation")
            step_id, effect_id = row["step_id"], row["node_id"]
        result = {key: deepcopy(record[key]) for key in ("outputs", "explicit_output", "failure", "disposition", "calls", "caller") if key in record}
        if record["status"] == "timed_out":
            result["termination_reason"] = "timed_out"
        record_latest_effect(lineage_id, effect_id, step_id, record["status"], record["finished_at"])
        storage.transition_step(connection, step_id, status={"succeeded": "completed", "timed_out": "failed"}.get(record["status"], record["status"]),
                                at=record["finished_at"], result=result)
        return True


def _delivery_for_event(work, wire_id, event_id):
    for item in (work or {}).get("deliveries", {}).values():
        if item["wire_id"] == wire_id and item["event_id"] == event_id:
            return item
    return {}


def settle_disposed_delivery(lineage_id: str, record: Mapping[str, Any]) -> None:
    identity = record["trigger_path_id"]
    with data_store().database.transaction() as connection:
        work = storage.work_in(connection, identity)
        item = _delivery_for_event(work, record.get("source_wire_id"), record.get("event_id"))
        if item:
            del work["deliveries"][item["step_id"]]
            storage.save_work_in(connection, identity, work)


def dispose_open_steps(lineage_id: str, identity: str, disposition: Mapping[str, Any]) -> str:
    """Fail the path's remaining open steps under an admin disposition, then settle it."""
    with data_store().database.transaction() as connection:
        work = storage.work_in(connection, identity)
        path = _path_in_lineage(connection, identity, lineage_id)
        if path["status"] != "active":
            return path["status"]
        if work["deliveries"]:
            from management_portal.hatg.contracts import InstructionError
            raise InstructionError("instruction.conflict", "流程仍有排队的投递，请先处理这些投递")
        work["result"]["disposition"] = dict(disposition)
        work.update(status="failed", dispatch_done=True, finished_at=disposition["occurred_at"])
        storage.save_work_in(connection, identity, work)
        for step_id, step in work["steps"].items():
            if step["status"] not in storage.STEP_TERMINAL:
                storage.transition_step(connection, step_id, status="failed", at=disposition["occurred_at"],
                                        result={"disposition": dict(disposition)})
        return "failed"


def delivery_waiting(lineage_id: str, wire_id: str, delivery: Mapping[str, Any]) -> None:
    event = delivery["event"]
    identity = (event.get("payload") or {})["trigger_path_id"]
    with data_store().database.transaction() as connection:
        _path_in_lineage(connection, identity, lineage_id)
        step_id = storage.step_id(identity, "operator", wire_id, str(delivery["cursor"]))
        work = storage.work_in(connection, identity)
        if work is None or step_id in work["deliveries"]:
            return
        work["deliveries"][step_id] = {
            "step_id": step_id, "event_id": event["id"], "wire_id": wire_id,
            "cursor": delivery["cursor"], "queued_at": delivery["queued_at"],
        }
        storage.save_work_in(connection, identity, work)


def delivery_settled(lineage_id: str, wire_id: str, delivery: Mapping[str, Any], *, status: str = "completed", error: str = "") -> None:
    with data_store().database.transaction() as connection:
        settle_delivery_in(connection, lineage_id, wire_id, delivery, status=status, error=error)


def settle_delivery_in(connection, lineage_id, wire_id, delivery, *, status, error=""):
    identity = delivery["event"]["payload"]["trigger_path_id"]
    key = str(delivery["cursor"])
    step_id = storage.step_id(identity, "operator", wire_id, key)
    _path_in_lineage(connection, identity, lineage_id)
    work = storage.work_in(connection, identity)
    if not work or step_id not in work["deliveries"]:
        return
    if status != "completed":
        storage.admit_step(connection, trigger_path_id=identity, kind="operator", node_id=wire_id,
                           activation_key=key, created_at=delivery["queued_at"], predecessors=[("", wire_id)])
        storage.transition_step(connection, step_id, status=status, at=now(), result={"error": error} if error else None)
        work = storage.work_in(connection, identity)
    del work["deliveries"][step_id]
    storage.save_work_in(connection, identity, work)
