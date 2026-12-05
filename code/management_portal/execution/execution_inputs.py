"""Message references admitted to one Execution; no graph identity or copied input bodies."""
from __future__ import annotations

from typing import Any, Iterable, Mapping
from datetime import timedelta
import re
from management_common.terminal_status import TERMINAL_STATUSES
from management_common.database.time import decode_times, iso_time, instant

COLUMNS = ("execution_id", "message_id", "role", "accepted_at")
DDL = """
CREATE TABLE execution_inputs (
    execution_id TEXT NOT NULL REFERENCES executions(execution_id),
    message_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('primary','member','info')),
    accepted_at TIMESTAMPTZ NOT NULL,
    input_retry_member JSONB,
    PRIMARY KEY (execution_id,message_id)
);
CREATE INDEX execution_inputs_message_idx ON execution_inputs(message_id,execution_id);
"""


def attach(store: Any, execution_id: str, inputs: Iterable[Mapping[str, str]]) -> None:
    values = tuple(inputs)
    store.database.write(lambda connection: attach_in(connection, execution_id, values))


def attach_reserved_inputs(connection, execution_id, values):
    """Attach inputs before the caller's execution reservation becomes visible."""
    from management_common.portal.database import _database_schema
    attach_in(connection, execution_id, values, prefix='"' + _database_schema("agent") + '".', trace_locked=True)


def lock_agent_trace(connection, agent_id, *, prefix=""):
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended('agent:' || %s, 0))", (agent_id,))
    connection.execute(
        f"SELECT s.sequence_key FROM {prefix}agents a JOIN {prefix}sequences s "
        "ON s.sequence_key=a.trace_sequence_key WHERE a.agent_id=%s FOR UPDATE OF s", (agent_id,),
    )


def attach_in(connection: Any, execution_id: str, values: Iterable[Mapping[str, str]], *, prefix: str = "", trace_locked=False) -> None:
    values = list(values)
    if not trace_locked and any(item["role"] == "primary" for item in values):
        row = connection.execute(f"SELECT agent_id FROM {prefix}executions WHERE execution_id=%s",
                                 (execution_id,)).fetchone()
        if row is None:
            raise KeyError(execution_id)
        lock_agent_trace(connection, row["agent_id"], prefix=prefix)
    execution = connection.execute(f"SELECT status,created_at FROM {prefix}executions WHERE execution_id=%s FOR UPDATE",
                                   (execution_id,)).fetchone()
    if execution is None:
        raise KeyError(execution_id)
    for item in values:
        message_id = str(item["message_id"])
        if not message_id:
            raise ValueError("Execution input requires a message ID")
        existing = connection.execute(
            f"SELECT role FROM {prefix}execution_inputs WHERE execution_id=%s AND message_id=%s",
            (execution_id,message_id),
        ).fetchone()
        if existing:
            if existing["role"] != item["role"]:
                raise ValueError("Execution input role is immutable")
            continue
        if execution["status"] in TERMINAL_STATUSES:
            raise ValueError("Cannot admit new input to a terminal Execution")
        connection.execute(f"INSERT INTO {prefix}execution_inputs VALUES(%s,%s,%s,%s)",
                           (execution_id,message_id,item["role"],
                            instant(item.get("accepted_at")) or execution["created_at"]))


def recent(store: Any, agent_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
    with store.database.read() as connection:
        executions = connection.execute(
            "SELECT e.execution_id,e.created_at,e.started_at,e.finished_at,e.status,i.message_id "
            "FROM executions e JOIN execution_inputs i USING(execution_id) "
            "WHERE e.agent_id=%s AND i.role='primary' "
            "ORDER BY e.created_at DESC,e.execution_id DESC LIMIT %s", (agent_id,limit),
        ).fetchall()
        identities = [row["execution_id"] for row in executions]
        inputs = connection.execute("SELECT * FROM execution_inputs WHERE execution_id=ANY(%s)",
                                    (identities,)).fetchall() if identities else []
    return [{**decode_times(row, {"created_at", "started_at", "finished_at"}), "infos": [{"message_id":i["message_id"],"held_at":iso_time(i["accepted_at"])}
                                   for i in inputs if i["execution_id"]==row["execution_id"] and i["role"]=="info"]}
            for row in executions]


def read_in(connection: Any, execution_id: str) -> list[dict[str, Any]]:
    """Return admitted references only; no message or Provider content is copied."""
    rows = connection.execute(
        "SELECT message_id,role,accepted_at FROM execution_inputs WHERE execution_id=%s "
        "ORDER BY accepted_at,message_id", (execution_id,),
    ).fetchall()
    return [{"message_id": row["message_id"], "role": row["role"], "accepted_at": iso_time(row["accepted_at"])}
            for row in rows]


def latest(store: Any, agent_id: str, message_id: str) -> dict[str, Any] | None:
    """Resolve an input reference to its most recent concrete Execution."""
    with store.database.read_current() as connection:
        row = connection.execute(
            "SELECT e.execution_id,e.status,e.created_at,e.finished_at FROM executions e "
            "JOIN execution_inputs i USING(execution_id) WHERE e.agent_id=%s AND i.message_id=%s "
            "ORDER BY e.created_at DESC,e.execution_id DESC LIMIT 1", (agent_id,message_id),
        ).fetchone()
        if row and row["status"] == "failed":
            from .input.continuations import outcomes
            outcome = outcomes(connection, [row])[row["execution_id"]]
            if outcome["execution_id"] != row["execution_id"]:
                row = connection.execute(
                    "SELECT execution_id,status,created_at,finished_at FROM executions WHERE execution_id=%s",
                    (outcome["execution_id"],),
                ).fetchone()
    return decode_times(row, {"created_at", "finished_at"}) if row is not None else None


def terminal(store: Any, agent_id: str, message_id: str, *, status: str, observed_at: str) -> dict[str, Any] | None:
    """Resolve a historical terminal fact without following a later retry.

    An input may belong to another execution by the time an asynchronous
    completion is delivered. Only the matching outcome already finished at
    the fact's observation time can be its cause.
    """
    if status not in TERMINAL_STATUSES:
        raise ValueError("terminal execution status required")
    observed = instant(observed_at)
    if observed is None:
        raise ValueError("terminal fact observation time required")
    # Society's older notices serialize whole seconds, while Agent records
    # retain microseconds. Interpret the serialized observation at its own
    # precision, otherwise a finish at .123 would be excluded by its own
    # notice rendered as :00Z. The next represented time bucket is excluded.
    precision = re.search(r":\d{2}(?:\.(\d+))?(?:Z|[+-]\d{2}:?\d{2})?$", str(observed_at).strip())
    digits = len(precision.group(1) or "") if precision else 6
    cutoff = observed + timedelta(microseconds=10 ** max(0, 6 - digits))
    with store.database.read_current() as connection:
        row = connection.execute(
            "SELECT e.execution_id,e.status,e.created_at,e.finished_at FROM executions e "
            "JOIN execution_inputs i USING(execution_id) WHERE e.agent_id=%s AND i.message_id=%s "
            "AND e.status=%s AND e.finished_at<%s "
            "ORDER BY e.finished_at DESC,e.created_at DESC,e.execution_id DESC LIMIT 1",
            (agent_id, message_id, status, cutoff),
        ).fetchone()
    return decode_times(row, {"created_at", "finished_at"}) if row is not None else None

