"""One PostgreSQL task lifecycle, enlisted in the business owner's transaction."""

from __future__ import annotations

import math
from datetime import datetime, timezone

from management_common.canonical_json import canonical_json
from management_common.portal.database import portal_database

from .attempts import current_attempt
from .kinds import declaration
from .schema import ACTIVE, MERGEABLE, install_schema, schema

__all__ = (
    "claim",
    "claim_one",
    "DEADLINE",
    "FINAL_STATES",
    "NOW",
    "OPEN_STATES",
    "archive_result",
    "claim_handoff",
    "clear_subject_input",
    "extend_cleanup",
    "extend_observation",
    "current_attempt",
    "database",
    "elect",
    "enqueue",
    "finish",
    "install",
    "list_tasks",
    "read_task",
    "record",
    "release_attempt",
    "release_scanner",
    "renew_handoff",
    "settle_cancellations",
    "settle_handoff",
    "renew",
    "request_cancel",
    "routing_key",
    "update_progress",
)


def database():
    return portal_database(schema="business_tasks")


def install():
    with database().install_schema() as c:
        install_schema(c)


_CREDENTIAL_FIELDS = frozenset(
    {
        "authorization",
        "cookie",
        "password",
        "api_key",
        "private_key",
        "client_secret",
        "credentials",
        "bearer",
        "token",
        "bearer_token",
        "access_token",
        "refresh_token",
    }
)


def _check_payload(value):
    if isinstance(value, dict):
        for name, child in value.items():
            if not isinstance(name, str) or name.casefold().replace("-", "_") in _CREDENTIAL_FIELDS:
                raise ValueError("Task facts require named fields without credentials")
            _check_payload(child)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_payload(item)


def _object(value):
    if not isinstance(value, dict):
        raise TypeError("Business task facts must be a JSON object")
    _check_payload(value)
    return canonical_json(value, allow_nan=False)


def routing_key(fields, payload, subject):
    if not fields:
        return None
    values = [subject if field == "subject" else payload.get(field) for field in fields]
    if any(isinstance(v, bool) or not isinstance(v, (str, int)) or v == "" for v in values):
        raise ValueError(f"Missing task routing field in {fields}")
    return str(values[0]) if len(values) == 1 else canonical_json(values)


def _row(cursor):
    row = cursor.fetchone()
    if isinstance(row, tuple):
        return dict(zip((column.name for column in cursor.description), row))
    return row


def _transaction(connection):
    from psycopg.pq import TransactionStatus

    raw = getattr(connection, "raw", connection)
    if raw.autocommit and raw.info.transaction_status == TransactionStatus.IDLE:
        raise ValueError("Business task admission requires a domain transaction")


def enqueue(connection, *, kind, task_id, payload, deadline_at=None, subject="", actor=""):
    """True for a new admission (including a newer coalesced input); False for replay."""
    _transaction(connection)
    if not all(isinstance(x, str) and x.strip() for x in (kind, task_id)):
        raise ValueError("Business task kind and task_id are required")
    if not isinstance(subject, str) or not isinstance(actor, str):
        raise TypeError("Task subject and actor must be strings")
    policy = declaration(kind)
    if deadline_at is None:
        deadline_at = datetime.now(timezone.utc) + policy.lifetime
    if not isinstance(deadline_at, datetime) or deadline_at.utcoffset() is None:
        raise ValueError("Business task deadline_at requires a timezone")
    encoded = _object(payload)
    order = routing_key(policy.order_by, payload, subject)
    merge = routing_key(policy.merge_by, payload, subject)
    s = schema()
    locks = [("input", kind, task_id)]
    if merge is not None:
        locks.append(("merge", kind, merge))
    if order is not None:
        locks.append(("order", policy.owner_service, order))
    for key in sorted(locks):
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (s + canonical_json(key),))
    # Both current and superseded IDs identify the same admission across a concurrent merge.
    existing = connection.execute(
        f"""SELECT CASE WHEN task_id=%s THEN
                    payload=%s::jsonb AND subject=%s AND actor=%s
                ELSE merged_inputs->%s::text = jsonb_build_array(%s::jsonb,%s::text,%s::text) END AS matches
            FROM {s}.tasks WHERE kind=%s AND
            (task_id=%s OR (merged_inputs <> '{{}}' AND merged_inputs ? %s))""",
        (task_id, encoded, subject, actor, task_id, encoded, subject, actor, kind, task_id, task_id),
    )
    match = _row(existing)
    if match:
        if not match["matches"]:
            raise ValueError("Business task identity reused with different business facts")
        return False
    if merge is not None:
        old = _row(
            connection.execute(
                f"SELECT * FROM {s}.tasks WHERE kind=%s AND merge_key=%s AND {MERGEABLE} FOR UPDATE",
                (kind, merge),
            )
        )
        if old:
            if old["order_key"] != order:
                raise ValueError("Task merge cannot change the order queue")
            connection.execute(
                f"""UPDATE {s}.tasks SET
                merged_inputs=merged_inputs || jsonb_build_object(task_id,jsonb_build_array(payload,subject,actor)),
                task_id=%s,payload=%s::jsonb,subject=%s,actor=%s,
                deadline_at=%s,next_attempt_at=least(clock_timestamp(),%s),updated_at=clock_timestamp()
                WHERE kind=%s AND task_id=%s""",
                (task_id, encoded, subject, actor, deadline_at, deadline_at, kind, old["task_id"]),
            )
            return True
    connection.execute(
        f"""INSERT INTO {s}.tasks(kind,task_id,owner_service,subject,actor,order_key,merge_key,
            payload,deadline_at,next_attempt_at,created_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,least(clock_timestamp(),%s),
            greatest(clock_timestamp(),(SELECT max(created_at)+interval '1 microsecond' FROM {s}.tasks
                WHERE owner_service=%s AND order_key=%s AND state IN {ACTIVE})))""",
        (
            kind,
            task_id,
            policy.owner_service,
            subject,
            actor,
            order,
            merge,
            encoded,
            deadline_at,
            deadline_at,
            policy.owner_service,
            order,
        ),
    )
    return True


PUBLIC_FIELDS = (
    "kind", "task_id", "subject", "actor", "owner_service", "state", "progress",
    "cancel_requested_at", "result_ref", "deadline_at", "next_attempt_at", "attempts",
    "last_error", "created_at", "updated_at", "ended_at",
)
_PUBLIC_SELECT = ", ".join(PUBLIC_FIELDS)


def read_task(connection, kind, task_id, *, public_only=False):
    """Read the canonical row, including when looking up an input merged before its first claim."""
    s = schema()
    row = _row(
        connection.execute(
            f"""SELECT {_PUBLIC_SELECT if public_only else "*"} FROM {s}.tasks WHERE kind=%s AND
                (task_id=%s OR (merged_inputs <> '{{}}' AND merged_inputs ? %s))""",
            (kind, task_id, task_id),
        )
    )
    return dict(row) if row else None


def list_tasks(
    connection,
    *,
    subject=None,
    actor=None,
    kind=None,
    owner_service=None,
    unfinished=False,
    limit=100,
    offset=0,
    after=None,
    public_only=False,
):
    clauses, args = [], []
    for column, value in [
        ("subject", subject),
        ("actor", actor),
        ("kind", kind),
        ("owner_service", owner_service),
    ]:
        if value is not None:
            clauses.append(column + "=%s")
            args.append(value)
    if unfinished:
        clauses.append(f"state IN {ACTIVE}")
    if after is not None:
        clauses.append("(created_at,kind,task_id)<(%s,%s,%s)")
        args.extend(after)
    where = " AND ".join(clauses) or "TRUE"
    cursor = connection.execute(
        f"""SELECT {_PUBLIC_SELECT if public_only else "*"} FROM {schema()}.tasks WHERE {where}
        ORDER BY created_at DESC,kind DESC,task_id DESC LIMIT %s OFFSET %s""",
        (*args, limit, offset),
    )
    columns = [column.name for column in cursor.description]
    return [dict(zip(columns, row)) if isinstance(row, tuple) else dict(row) for row in cursor]


def request_cancel(connection, kind, task_id):
    """Record intent only for this generation; a worker settles it under its lease."""
    return bool(
        connection.execute(
            f"""UPDATE {schema()}.tasks SET cancel_requested_at=clock_timestamp(),
        next_attempt_at=least(clock_timestamp(),next_attempt_at),updated_at=clock_timestamp()
        WHERE kind=%s AND task_id=%s AND state IN {ACTIVE} AND cancel_requested_at IS NULL""",
            (kind, task_id),
        ).rowcount
    )


def elect(connection, owner, seconds, *, owner_service="Web"):
    return bool(
        connection.execute(
            f"""UPDATE {schema()}.scanner SET owner=%s,
        lease_until=clock_timestamp()+%s*interval '1 second'
        WHERE owner_service=%s AND (owner=%s OR owner IS NULL OR lease_until<=clock_timestamp())""",
            (owner, seconds, owner_service, owner),
        ).rowcount
    )


def holds_scanner(connection, owner, *, owner_service):
    """Fence a scanner-owned write through commit, including during leader handover."""
    return bool(connection.execute(
        f"SELECT 1 FROM {schema()}.scanner WHERE owner_service=%s AND owner=%s "
        "AND lease_until>clock_timestamp() FOR SHARE", (owner_service, owner),
    ).fetchone())


def release_scanner(connection, owner, *, owner_service="Web"):
    connection.execute(
        f"UPDATE {schema()}.scanner SET owner=NULL,lease_until=NULL WHERE owner=%s AND owner_service=%s",
        (owner, owner_service),
    )


def _claim_kind(c, owner, owner_service, kind, task_id, expired, seconds):
    s = schema()
    deadline = "<=" if expired else ">"
    state = "expiring" if expired else "running"
    exact_id = "AND t.task_id=%s" if task_id is not None else ""
    params = [owner_service, kind]
    if task_id is not None:
        params.append(task_id)
    row = _row(
        c.execute(
            f"""WITH due AS (
        SELECT t.kind,t.task_id FROM {s}.tasks t
        WHERE t.owner_service=%s AND t.kind=%s {exact_id} AND t.state IN {ACTIVE}
          AND coalesce(t.lease_until,t.next_attempt_at)<=statement_timestamp()
          AND t.deadline_at {deadline} statement_timestamp()
          AND (t.order_key IS NULL OR NOT EXISTS (
              SELECT 1 FROM {s}.tasks prior WHERE prior.owner_service=t.owner_service
              AND prior.order_key=t.order_key AND prior.state IN {ACTIVE}
              AND (prior.created_at,prior.kind,prior.task_id)<(t.created_at,t.kind,t.task_id)))
        ORDER BY {"t.deadline_at," if expired else ""} coalesce(t.lease_until,t.next_attempt_at),t.created_at,t.task_id
        LIMIT 1 FOR UPDATE OF t SKIP LOCKED)
        UPDATE {s}.tasks t SET state=%s,attempts=t.attempts+1,lease_owner=%s,
            lease_until=least(CASE WHEN %s THEN t.deadline_at END, clock_timestamp()+%s*interval '1 second'),
            updated_at=clock_timestamp()
        FROM due WHERE (t.kind,t.task_id)=(due.kind,due.task_id) RETURNING t.*""",
            (*params, state, owner, not expired, seconds),
        )
    )
    return dict(row) if row else None


def claim_one(connection, owner, kind, task_id, *, owner_service, lease_seconds, expired=False):
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("An exact task ID is required")
    return _claim_kind(connection, owner, owner_service, kind, task_id, expired, lease_seconds)


def next_wakeup(connection, owner_service):
    """Seconds to a future lease/retry or deadline, including uninstalled kinds."""
    s = schema()
    row = connection.execute(f"""
        SELECT extract(epoch FROM least(
            (SELECT min(coalesce(lease_until,next_attempt_at)) FROM {s}.tasks
             WHERE owner_service=%s AND state IN {ACTIVE}
               AND coalesce(lease_until,next_attempt_at)>transaction_timestamp()),
            (SELECT min(deadline_at) FROM {s}.tasks
             WHERE owner_service=%s AND state IN {ACTIVE} AND deadline_at>transaction_timestamp())
        ) - statement_timestamp())
        """, (owner_service, owner_service)).fetchone()
    value = next(iter(row.values())) if isinstance(row, dict) else row[0]
    return 60.0 if value is None else min(60.0, max(0.0, float(value)))


def _due_kinds(connection, owner_service, kinds, expired):
    # Walk the owner/time index before testing the other lane's timestamp.
    # A page containing only blocked or uninstalled kinds cannot hide later work.
    ready = "coalesce(lease_until,next_attempt_at)"
    when = "deadline_at" if expired else ready
    eligible = f"{ready} <= scan.cutoff" if expired else "deadline_at > scan.cutoff"
    registered = set(kinds)
    found = set()
    resume = ()
    scan_time = ()
    page_size = 64
    while True:
        after = f"AND ({when},kind,task_id) > (%s,%s,%s)" if resume else ""
        cutoff = "%s::timestamptz" if resume else "statement_timestamp()"
        rows = connection.execute(
            f"""SELECT kind, task_id, {when} AS due_at, ({eligible}) AS eligible, scan.cutoff
                FROM {schema()}.tasks CROSS JOIN (SELECT {cutoff} AS cutoff) scan
                WHERE owner_service=%s AND state IN {ACTIVE} AND {when} <= scan.cutoff {after}
                ORDER BY {when},kind,task_id LIMIT %s""",
            (*scan_time, owner_service, *resume, page_size),
        ).fetchall()
        for row in rows:
            kind, task_id, due_at, eligible_now, as_of = row if isinstance(row, tuple) else (
                row["kind"], row["task_id"], row["due_at"], row["eligible"], row["cutoff"]
            )
            if eligible_now and (expired or kind in registered):
                found.add(kind)
        if len(rows) < page_size or (not expired and found == registered):
            return found
        resume = (due_at, kind, task_id)
        scan_time = (as_of,)


def claim(connection, owner, kinds, *, expired, limit, lease_seconds, owner_service="Web"):
    if limit <= 0:
        return []
    s = schema()
    cursor = "expiry_cursor" if expired else "run_cursor"
    due = _due_kinds(connection, owner_service, kinds, expired)
    if not due:
        return []
    last = _row(
        connection.execute(f"SELECT {cursor} FROM {s}.scanner WHERE owner_service=%s", (owner_service,))
    )[cursor]
    remaining = sorted(due, key=lambda kind: (kind <= last, kind))
    jobs = []
    while remaining and len(jobs) < limit:
        another = []
        for kind in remaining:
            job = _claim_kind(connection, owner, owner_service, kind, None, expired, lease_seconds)
            if job:
                jobs.append(job)
                if len(jobs) == limit:
                    break
                another.append(kind)
        remaining = another
    if jobs:
        connection.execute(
            f"UPDATE {s}.scanner SET {cursor}=%s WHERE owner_service=%s", (jobs[-1]["kind"], owner_service)
        )
    return jobs


_OWNED = "kind=%s AND task_id=%s AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp()"


def _identity(job):
    return (job["kind"], job["task_id"], job["lease_owner"], job["attempts"])


def owned_attempt(connection, job):
    return _row(connection.execute(f"SELECT * FROM {schema()}.tasks WHERE {_OWNED}", _identity(job)))


def renew(connection, jobs, lease_seconds):
    for job in jobs:
        connection.execute(
            f"""UPDATE {schema()}.tasks SET lease_until=least(
                CASE WHEN state='running' THEN deadline_at END,clock_timestamp()+%s*interval '1 second')
            WHERE {_OWNED}""",
            (lease_seconds, *_identity(job)),
        )


def update_progress(connection, job, progress, *, min_interval=0.25, force=False):
    """Sample changed progress under the attempt fence. Flush the producer's latest
    snapshot with force=True at a phase boundary, or atomically in finish(progress=...).
    """
    encoded = _object(progress)
    return bool(
        connection.execute(
            f"""UPDATE {schema()}.tasks SET progress=%s::jsonb,updated_at=clock_timestamp()
        WHERE {_OWNED} AND progress<>%s::jsonb AND
        (%s OR progress='{{}}'::jsonb OR updated_at<=clock_timestamp()-%s*interval '1 second')""",
            (encoded, *_identity(job), encoded, force, min_interval),
        ).rowcount
    )


def finish(connection, job, *, delay=None, error="", result_ref=None, progress=None, state=None, defer_cancel=False):
    """Fenced acknowledgement. Supply final progress to flush a throttled observation."""
    if delay is not None and (isinstance(delay, bool) or not math.isfinite(delay) or delay <= 0):
        raise ValueError("Retry delay must be finite and positive")
    if state is not None and (state not in ("failed", "succeeded", "cancelled") or delay is not None):
        raise ValueError("Invalid terminal state")
    expires = job["state"] == "expiring"
    if defer_cancel:
        # Lock the same row as request_cancel before deciding how to finish.
        # Preserve a domain terminal already recorded by the callback.
        current = _row(connection.execute(
            f"SELECT cancel_requested_at FROM {schema()}.tasks WHERE {_OWNED} FOR UPDATE", _identity(job)))
        if current is None:
            return False
        if current["cancel_requested_at"] is not None:
            wait = (delay or 0) if job["cancel_requested_at"] is not None else 0
            return bool(connection.execute(
                f"""UPDATE {schema()}.tasks SET state='queued', ended_at=NULL, lease_owner=NULL,
                    lease_until=NULL, next_attempt_at=clock_timestamp()+%s*interval '1 second',
                    updated_at=clock_timestamp(), last_error=%s WHERE {_OWNED}""",
                (wait, error, *_identity(job))).rowcount)
    target = "queued" if delay is not None else (state or ("failed" if expires else "succeeded"))
    reason = error or (
        "Business task deadline exceeded"
        if expires
        else "Waiting for retry"
        if delay is not None
        else "Task failed"
        if state == "failed"
        else ""
    )
    return bool(
        connection.execute(
            f"""UPDATE {schema()}.tasks SET
        state=CASE WHEN cancel_requested_at IS NOT NULL THEN 'cancelled' ELSE %s END,
        ended_at=CASE WHEN cancel_requested_at IS NOT NULL OR %s THEN clock_timestamp() END,
        next_attempt_at=least(CASE WHEN %s THEN deadline_at END,clock_timestamp()+%s*interval '1 second'),
        last_error=%s,result_ref=coalesce(%s::jsonb,result_ref),progress=coalesce(%s::jsonb,progress),
        updated_at=clock_timestamp(),lease_owner=NULL,lease_until=NULL WHERE {_OWNED}""",
            (
                target,
                delay is None,
                not expires,
                delay or 0,
                reason,
                _object(result_ref) if result_ref is not None else None,
                _object(progress) if progress is not None else None,
                *_identity(job),
            ),
        ).rowcount
    )


# Owner reports enlist the caller's transaction, just like enqueue(). Scanner
# acknowledgements still use finish() to arbitrate concurrent cancellation.
OPEN_STATES = ("queued", "running", "expiring")
FINAL_STATES = ("succeeded", "cancelled", "failed")
NOW = object()
DEADLINE = object()
_FIELDS = {"created_at", "updated_at", "next_attempt_at", "deadline_at", "ended_at",
           "last_error", "subject", "actor", "order_key", "merge_key"}
_JSON_FIELDS = {"payload", "progress", "result_ref"}


def record(connection, kind, task_id=None, *, subjects=None, order_key=None,
           values=None, merge=None, remove=None, terminal=None, cancelled_at=None,
           states=None, attempts=None, unexpired=False, admitted_here=False,
           actor=None, attempt=None, uncancelled=False, missing=None, touch=True,
           payload_contains=None, unless_progress=None, last_error=None, finished_at=None):
    """Apply an owner's observations atomically to an exact task or a scoped set.

    JSON patches merge with the current value under the row lock. Terminal
    reports release the lease and preserve the first end time by default.
    Match conditions are tested by the write, including after lock contention.
    """
    _transaction(connection)
    where, keys = _report_scope(kind, task_id, subjects, order_key, states, attempts, actor, attempt,
                                last_error, unexpired, admitted_here, uncancelled, missing,
                                payload_contains, unless_progress)
    updates, args = _report_fields(values, merge, remove, terminal, cancelled_at, touch, finished_at)
    return connection.execute(f"UPDATE {schema()}.tasks SET {', '.join(updates)} WHERE {' AND '.join(where)}",
                              (*args, *keys)).rowcount


def _report_scope(kind, task_id, subjects, order_key, states, attempts, actor, attempt, last_error,
                  unexpired, admitted_here, uncancelled, missing, payload_contains, unless_progress):
    if all(x is None for x in (task_id, subjects, order_key, actor)):
        raise ValueError("Task write requires an identity or scope")
    where = ["kind=%s", "owner_service=%s"]
    keys = [kind, declaration(kind).owner_service]
    for name, value in (("task_id", task_id), ("order_key", order_key), ("actor", actor),
                        ("last_error", last_error), ("attempts", attempts)):
        if value is not None:
            where.append(f"{name}=%s")
            keys.append(value)
    for name, choices in (("subject", subjects), ("state", states)):
        if choices is not None:
            where.append(f"{name}=ANY(%s)")
            keys.append(list(choices))
    if admitted_here:
        where.extend(("state='queued'", "attempts=0", "xmin=pg_current_xact_id()::xid"))
    if unexpired:
        where.append("deadline_at>clock_timestamp()")
    if uncancelled:
        where.append("cancel_requested_at IS NULL")
    if attempt is not None:
        if (kind, task_id) != (attempt["kind"], attempt["task_id"]):
            raise ValueError("Task attempt identity mismatch")
        where.extend(("lease_owner=%s", "attempts=%s", "lease_until>clock_timestamp()"))
        keys.extend((attempt["lease_owner"], attempt["attempts"]))
    if payload_contains is not None:
        where.append("payload @> %s::jsonb")
        keys.append(_object(payload_contains))
    if unless_progress is not None:
        where.append("NOT progress @> %s::jsonb")
        keys.append(_object(unless_progress))
    if missing:
        column, key = missing
        if column not in _JSON_FIELDS:
            raise ValueError("Expected a task JSON field")
        where.append(f"NOT jsonb_exists({column}, %s)")
        keys.append(key)
    return where, keys


def _report_fields(values, merge, remove, terminal, cancelled_at, touch, finished_at):
    values = dict(values or {})
    if touch:
        values.setdefault("updated_at", NOW)
    updates = []
    args = []
    merge = merge or {}
    remove = remove or {}
    if values.keys() & (merge.keys() | remove.keys()):
        raise ValueError("Cannot replace and patch the same task field")
    for column, value in values.items():
        if column in _JSON_FIELDS:
            updates.append(f"{column}=%s::jsonb")
            args.append(_object(value))
        elif column not in _FIELDS:
            raise ValueError(f"Unsupported task field: {column}")
        elif value is NOW:
            updates.append(f"{column}=clock_timestamp()")
        elif value is DEADLINE and column == "next_attempt_at":
            updates.append("next_attempt_at=deadline_at")
        else:
            updates.append(f"{column}=%s")
            args.append(value)
    for column in sorted(merge.keys() | remove.keys()):
        if column not in _JSON_FIELDS:
            raise ValueError("Expected a task JSON field")
        expr = column
        for path in remove.get(column, ()):
            expr += " #- %s::text[]"
            args.append(list(path))
        if column in merge:
            expr = "(" + expr + ") || %s::jsonb"
            args.append(_object(merge[column]))
        updates.append(f"{column}={expr}")
    if terminal is not None:
        if terminal not in FINAL_STATES:
            raise ValueError("Invalid task terminal state")
        updates.extend(("state=%s", "lease_owner=NULL", "lease_until=NULL"))
        args.append(terminal)
        if "ended_at" not in values:
            updates.append("ended_at=coalesce(ended_at,%s::timestamptz,clock_timestamp())")
            args.append(finished_at)
    if cancelled_at is NOW:
        updates.append("cancel_requested_at=coalesce(cancel_requested_at,clock_timestamp())")
    elif cancelled_at is not None:
        updates.append("cancel_requested_at=coalesce(cancel_requested_at,%s)")
        args.append(cancelled_at)
    if not updates:
        raise ValueError("Empty task report")
    return updates, args



def settle_cancellations(connection, owner_service, handled_kinds, limit):
    s = schema()
    return connection.execute(f"""WITH requested AS (
            SELECT kind, task_id FROM {s}.tasks WHERE owner_service=%s
              AND state IN {ACTIVE} AND cancel_requested_at IS NOT NULL AND NOT (kind=ANY(%s))
              AND (lease_until IS NULL OR lease_until<=statement_timestamp())
            ORDER BY cancel_requested_at,kind,task_id LIMIT %s FOR UPDATE SKIP LOCKED)
        UPDATE {s}.tasks t SET state='cancelled',ended_at=clock_timestamp(),updated_at=clock_timestamp(),
            lease_owner=NULL,lease_until=NULL FROM requested r WHERE (t.kind,t.task_id)=(r.kind,r.task_id)""",
        (owner_service, list(handled_kinds), limit)).rowcount


def release_attempt(connection, attempt, delay=0):
    """Release an inline claim for another worker without acknowledging it."""
    return connection.execute(f"""UPDATE {schema()}.tasks SET state='queued',lease_owner=NULL,lease_until=NULL,
        next_attempt_at=least(deadline_at,clock_timestamp()+%s*interval '1 second'),updated_at=clock_timestamp()
        WHERE {_OWNED} AND state='running'""", (delay, *_identity(attempt))).rowcount


def extend_observation(connection, kind, task_id, *, threshold, horizon):
    return connection.execute(f"""UPDATE {schema()}.tasks SET deadline_at=now()+%s
        WHERE kind=%s AND task_id=%s AND ended_at IS NULL AND deadline_at<now()+%s""",
        (horizon, kind, task_id, threshold)).rowcount


def claim_handoff(connection, kind, task_id, holder, seconds, progress):
    """Called after the owner selects and locks a handoff eligible for this holder."""
    row = _row(connection.execute(f"""UPDATE {schema()}.tasks SET state='running',lease_owner=%s,
        lease_until=least(deadline_at,clock_timestamp()+%s*interval '1 second'),
        updated_at=now(),progress=%s::jsonb WHERE kind=%s AND task_id=%s AND owner_service=%s
        AND deadline_at>clock_timestamp() AND cancel_requested_at IS NULL
        AND (state='queued' OR (state='running' AND lease_until<=clock_timestamp())) RETURNING lease_until""",
        (holder, seconds, _object(progress), kind, task_id, declaration(kind).owner_service)))
    return row["lease_until"] if row is not None else None


def renew_handoff(connection, job, seconds):
    return _row(connection.execute(f"""UPDATE {schema()}.tasks SET
        lease_until=least(deadline_at,clock_timestamp()+%s*interval '1 second'),updated_at=clock_timestamp()
        WHERE {_OWNED} AND state='running' AND deadline_at>clock_timestamp() AND cancel_requested_at IS NULL
        RETURNING lease_until""", (seconds, *_identity(job))))


def settle_handoff(connection, job, *, state, progress, result, payload_patch, drop_keys, error, next_at):
    if state not in (*FINAL_STATES, "queued"):
        raise ValueError("Invalid handoff outcome")
    return connection.execute(f"""UPDATE {schema()}.tasks SET state=%s,progress=%s::jsonb,
        payload=(payload-%s::text[])||%s::jsonb,updated_at=now(),
        ended_at=CASE WHEN %s THEN now() END,result_ref=%s::jsonb,last_error=%s,lease_until=NULL,
        lease_owner=NULL,next_attempt_at=coalesce(%s,deadline_at) WHERE {_OWNED}
        AND state='running' AND deadline_at>clock_timestamp() AND cancel_requested_at IS NULL""",
        (state, _object(progress), list(drop_keys), _object(payload_patch), state in FINAL_STATES,
         _object(result), error, next_at, *_identity(job))).rowcount


def archive_result(connection, kind, task_id, *, subject, actor, result, evidence_keys, created_at, lifetime, admit_missing):
    """Preserve an owner's proven generation and refuse conflicting identity or evidence."""
    if not evidence_keys:
        raise ValueError("Missing archive evidence keys")
    owner = declaration(kind).owner_service
    return connection.execute(f"""INSERT INTO {schema()}.tasks AS t
        (kind,task_id,owner_service,subject,actor,payload,result_ref,state,created_at,deadline_at,ended_at)
        SELECT %s,%s,%s,%s,%s,'{{}}'::jsonb,%s::jsonb,'succeeded',%s,%s::timestamptz+%s,clock_timestamp()
        WHERE %s OR EXISTS (SELECT 1 FROM {schema()}.tasks WHERE kind=%s AND task_id=%s)
        ON CONFLICT (kind,task_id) DO UPDATE SET state='succeeded',ended_at=coalesce(t.ended_at,clock_timestamp()),
            lease_owner=NULL,lease_until=NULL,updated_at=clock_timestamp(),result_ref=t.result_ref||excluded.result_ref
        WHERE (t.owner_service,t.subject,t.actor)=(excluded.owner_service,excluded.subject,excluded.actor)
          AND t.state IN ('queued','running','succeeded') AND t.cancel_requested_at IS NULL AND t.payload='{{}}'::jsonb
          AND NOT EXISTS (SELECT FROM unnest(%s::text[]) AS evidence(key)
              WHERE t.result_ref ? evidence.key AND t.result_ref->evidence.key IS DISTINCT FROM excluded.result_ref->evidence.key)""",
        (kind,task_id,owner,subject,actor,_object(result),created_at,created_at,lifetime,admit_missing,
         kind,task_id,list(evidence_keys))).rowcount


def clear_subject_input(connection, kind, subjects, *, cancel_open=False):
    """Discard retained inputs, optionally waking active tasks for cancellation."""
    return connection.execute(f"""UPDATE {schema()}.tasks SET payload=payload-'input',
        cancel_requested_at=CASE WHEN %s AND ended_at IS NULL THEN coalesce(cancel_requested_at,now()) ELSE cancel_requested_at END,
        next_attempt_at=CASE WHEN %s AND ended_at IS NULL THEN least(next_attempt_at,now()) ELSE next_attempt_at END,
        updated_at=now() WHERE kind=%s AND subject=ANY(%s) AND (payload ? 'input' OR (%s AND ended_at IS NULL))""",
        (cancel_open, cancel_open, kind, sorted(subjects), cancel_open)).rowcount


def extend_cleanup(connection, kind, task_id, actor, item, routes):
    """Add an object and its routes while the deletion transaction owns the new row."""
    _transaction(connection)
    return connection.execute(f"""UPDATE {schema()}.tasks SET
        payload=jsonb_set(jsonb_set(payload,'{{objects}}',payload->'objects'||jsonb_build_array(%s::jsonb)),
            '{{steps}}',(SELECT coalesce(jsonb_agg(name ORDER BY name),'[]'::jsonb) FROM
                (SELECT jsonb_array_elements_text(payload->'steps') AS name UNION SELECT unnest(%s::text[])) paths))
            ||jsonb_build_object('routes',(payload->'routes')||%s::jsonb)
        WHERE kind=%s AND task_id=%s AND actor=%s AND state='queued' AND attempts=0
          AND xmin=pg_current_xact_id()::xid AND owner_service=%s""",
        (_object(item), list(routes), _object(routes), kind, task_id, actor, declaration(kind).owner_service)).rowcount
