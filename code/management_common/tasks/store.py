"""One PostgreSQL task lifecycle, enlisted in the business owner's transaction."""

from __future__ import annotations
from management_common.clock import utc_now

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from management_common.canonical_json import canonical_json
from management_common.portal.database import portal_database
from management_common.postgres.database import row_mapping, row_values, statement_batch

from .attempts import current_attempt
from .kinds import declaration
from .schema import STATE, OPEN_STATES, ACTIVE, MERGEABLE, install_schema, schema, task_table

__all__ = (
    "Match",
    "acquire_lease",
    "lock_attempt",
    "locked_task",
    "renew_lease",
    "lock_scanner",
    "claim",
    "claim_one",
    "DEADLINE",
    "FINAL_STATES",
    "NOW",
    "WAKE",
    "OPEN_STATES",
    "current_attempt",
    "database",
    "elect",
    "enqueue",
    "finish",
    "install",
    "list_tasks",
    "read_task",
    "record",
    "release_scanner",
    "scan_schedule",
    "settle_cancellations",
    "renew",
    "request_cancel",
    "routing_key",
    "update_progress",
)


def database():
    return portal_database(schema=STATE.owner)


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
    return row_mapping(cursor, cursor.fetchone())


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
        deadline_at = utc_now() + policy.lifetime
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
    # Keep the lock keys and acquisition order compatible with existing writers.
    # A separate statement after waiting gets a fresh READ COMMITTED snapshot.
    with statement_batch(connection):
        connection.execute(
            """SELECT pg_advisory_xact_lock(hashtextextended(lock_key,0))
               FROM unnest(%s::text[]) WITH ORDINALITY AS keys(lock_key,seq) ORDER BY seq""",
            ([s + canonical_json(key) for key in sorted(locks)],),
        )
        # A claim that wins the race removes the row from the partial unique index:
        # the new work then gets its own place behind the running attempt. A merge
        # keeps the original position and each superseded ID's immutable facts.
        result = connection.execute(
            f"""WITH incoming(kind,task_id,owner_service,subject,actor,order_key,merge_key,payload,deadline_at) AS (
                VALUES (%s::text,%s::text,%s::text,%s::text,%s::text,%s::text,%s::text,%s::jsonb,%s::timestamptz)
            ), previous AS (
                SELECT t.payload=i.payload AND t.subject=i.subject AND t.actor=i.actor AS matches
                FROM incoming i JOIN {task_table()} t USING (kind,task_id)
                UNION ALL
                SELECT t.merged_inputs->i.task_id = jsonb_build_array(i.payload,i.subject,i.actor)
                FROM incoming i JOIN {task_table()} t USING (kind)
                WHERE t.merged_inputs <> '{{}}' AND t.merged_inputs ? i.task_id
            ), written AS (
                INSERT INTO {task_table()} AS t(kind,task_id,owner_service,subject,actor,order_key,merge_key,
                    payload,deadline_at,next_attempt_at,created_at)
                SELECT i.*,least(clock_timestamp(),i.deadline_at),
                    greatest(clock_timestamp(),(SELECT max(created_at)+interval '1 microsecond'
                        FROM {task_table()} WHERE owner_service=i.owner_service AND order_key=i.order_key
                        AND state IN {ACTIVE}))
                FROM incoming i WHERE NOT EXISTS (SELECT FROM previous)
                ON CONFLICT (kind,merge_key) WHERE {MERGEABLE} DO UPDATE SET
                    merged_inputs=t.merged_inputs || jsonb_build_object(t.task_id,jsonb_build_array(t.payload,t.subject,t.actor)),
                    task_id=excluded.task_id,payload=excluded.payload,subject=excluded.subject,actor=excluded.actor,
                    deadline_at=excluded.deadline_at,next_attempt_at=excluded.next_attempt_at,updated_at=clock_timestamp()
                WHERE t.order_key IS NOT DISTINCT FROM excluded.order_key
                RETURNING 1
            ) SELECT EXISTS(SELECT FROM written), (SELECT matches FROM previous)""",
            (kind, task_id, policy.owner_service, subject, actor, order, merge, encoded, deadline_at),
        )
    inserted, matches = row_values(result.fetchone())
    if inserted:
        return True
    if matches is None:
        raise ValueError("Task merge cannot change the order queue")
    if not matches:
        raise ValueError("Business task identity reused with different business facts")
    return False


PUBLIC_FIELDS = (
    "kind", "task_id", "subject", "actor", "owner_service", "state", "progress",
    "cancel_requested_at", "result_ref", "deadline_at", "next_attempt_at", "attempts",
    "last_error", "created_at", "updated_at", "ended_at",
)
_PUBLIC_SELECT = ", ".join(PUBLIC_FIELDS)


def read_task(connection, kind, task_id, *, public_only=False):
    """Read the canonical row, including when looking up an input merged before its first claim."""
    row = _row(
        connection.execute(
            f"""SELECT {_PUBLIC_SELECT if public_only else "*"} FROM {task_table()} WHERE kind=%s AND
                (task_id=%s OR (merged_inputs <> '{{}}' AND merged_inputs ? %s))""",
            (kind, task_id, task_id),
        )
    )
    return row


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
        f"""SELECT {_PUBLIC_SELECT if public_only else "*"} FROM {task_table()} WHERE {where}
        ORDER BY created_at DESC,kind DESC,task_id DESC LIMIT %s OFFSET %s""",
        (*args, limit, offset),
    )
    return [row_mapping(cursor, row) for row in cursor]


def request_cancel(connection, kind, task_id):
    """Record intent only for this generation; a worker settles it under its lease."""
    return bool(
        connection.execute(
            f"""UPDATE {task_table()} SET cancel_requested_at=clock_timestamp(),
        next_attempt_at=least(clock_timestamp(),next_attempt_at),updated_at=clock_timestamp()
        WHERE kind=%s AND task_id=%s AND state IN {ACTIVE} AND cancel_requested_at IS NULL""",
            (kind, task_id),
        ).rowcount
    )


def elect(connection, owner, seconds, *, owner_service):
    return bool(
        connection.execute(
            f"""UPDATE {schema()}.scanner SET owner=%s,
        lease_until=clock_timestamp()+%s*interval '1 second'
        WHERE owner_service=%s AND (owner=%s OR owner IS NULL OR lease_until<=clock_timestamp())""",
            (owner, seconds, owner_service, owner),
        ).rowcount
    )


def lock_scanner(connection, owner, *, owner_service):
    """Fence a scanner-owned write through commit, including during leader handover."""
    _transaction(connection)
    return bool(connection.execute(
        f"SELECT 1 FROM {schema()}.scanner WHERE owner_service=%s AND owner=%s "
        "AND lease_until>clock_timestamp() FOR SHARE", (owner_service, owner),
    ).fetchone())


def release_scanner(connection, owner, *, owner_service):
    connection.execute(
        f"UPDATE {schema()}.scanner SET owner=NULL,lease_until=NULL WHERE owner=%s AND owner_service=%s",
        (owner, owner_service),
    )


def _deadline(expired):
    return f"t.deadline_at {'<=' if expired else '>'} statement_timestamp()"


def _due(expired):
    return f"""t.state IN {ACTIVE}
        AND coalesce(t.lease_until,t.next_attempt_at)<=statement_timestamp()
        AND {_deadline(expired)}"""


def _due_candidates():
    # Start from the owner's ready range. Keep the deadline and stream checks
    # outside it: a deadline in the future also matches every sleeping timer.
    # OFFSET 0 keeps those filters outside. The scalar subquery gives both
    # probes and claims a single runtime bound on the expression index even
    # when almost every historical next_attempt_at is in the past.
    return f"""(SELECT ctid AS version,owner_service,kind,task_id,order_key,created_at,deadline_at,
                       coalesce(lease_until,next_attempt_at) AS ready_at
                FROM {task_table()} WHERE owner_service=%s AND state IN {ACTIVE}
                AND coalesce(lease_until,next_attempt_at)<=(SELECT statement_timestamp())
                ORDER BY coalesce(lease_until,next_attempt_at) OFFSET 0) t"""


def _stream_head():
    # A live, sleeping, expired or uninstalled predecessor still owns the front
    # of its stream. Check against all active kinds of this owner.
    return f"""(t.order_key IS NULL OR NOT EXISTS (
        SELECT 1 FROM {task_table()} prior WHERE prior.owner_service=t.owner_service
        AND prior.order_key=t.order_key AND prior.state IN {ACTIVE}
        AND (prior.created_at,prior.kind,prior.task_id)<(t.created_at,t.kind,t.task_id)))"""


_CLAIM_CHANGES = """state=%s,attempts=t.attempts+1,lease_owner=%s,
    lease_until=least(CASE WHEN %s THEN t.deadline_at END, clock_timestamp()+%s*interval '1 second'),
    updated_at=clock_timestamp()"""


def _lease(owner, expired, seconds):
    return ("expiring" if expired else "running", owner, not expired, seconds)


def claim_one(connection, owner, kind, task_id, *, owner_service, lease_seconds, expired=False):
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("An exact task ID is required")
    return _row(connection.execute(
        f"""WITH due AS (
            SELECT t.kind,t.task_id FROM {task_table()} t
            WHERE t.owner_service=%s AND t.kind=%s AND t.task_id=%s AND {_due(expired)} AND {_stream_head()}
            FOR UPDATE OF t SKIP LOCKED)
        UPDATE {task_table()} t SET {_CLAIM_CHANGES}
        FROM due WHERE (t.kind,t.task_id)=(due.kind,due.task_id) RETURNING t.*""",
        (owner_service, kind, task_id, *_lease(owner, expired, lease_seconds)),
    ))


def _default_cancellations():
    return f"""owner_service=%s AND state IN {ACTIVE}
        AND cancel_requested_at IS NOT NULL AND NOT (kind=ANY(%s::text[]))
        AND (lease_until IS NULL OR lease_until<=statement_timestamp())"""


@dataclass(frozen=True)
class ScanSchedule:
    delay: float
    cancellations: bool
    expired: bool
    runnable: bool


def scan_schedule(connection, owner_service, kinds, cancel_handlers, *, run_slots, expiry_slots):
    """Probe only this owner's active indexes before attempting any writes.

    Notifications also arrive for claims, completions and blocked queue tails.
    The probes are hints, never a substitute for locking and rechecking a claim.
    Keep future deadlines even for kinds with no installed handler.
    """
    row = connection.execute(f"""
        SELECT extract(epoch FROM least(
            (SELECT min(coalesce(lease_until,next_attempt_at)) FROM {task_table()}
             WHERE owner_service=%s AND state IN {ACTIVE}
               AND coalesce(lease_until,next_attempt_at)>statement_timestamp()),
            (SELECT min(deadline_at) FROM {task_table()}
             WHERE owner_service=%s AND state IN {ACTIVE} AND deadline_at>statement_timestamp())
        ) - statement_timestamp()) AS delay,
        EXISTS(SELECT FROM {task_table()} WHERE {_default_cancellations()}) AS cancellations,
        %s AND EXISTS(SELECT FROM {task_table()} t
            WHERE t.owner_service=%s AND {_due(True)} AND {_stream_head()}) AS expired,
        %s AND EXISTS(SELECT FROM {_due_candidates()}
            WHERE t.kind=ANY(%s::text[]) AND {_deadline(False)} AND {_stream_head()}) AS runnable
        """, (owner_service, owner_service, owner_service, list(cancel_handlers),
              expiry_slots > 0, owner_service, run_slots > 0, owner_service, list(kinds))).fetchone()
    delay, cancellations, expired, runnable = row_values(row)
    seconds = 60.0 if delay is None else min(60.0, max(0.0, float(delay)))
    return ScanSchedule(seconds, cancellations, expired, runnable)


def claim(connection, owner, kinds, *, expired, limit, lease_seconds, owner_service):
    """Rotate kinds and lease one batch of available stream heads atomically."""
    if limit <= 0:
        return []
    cursor = "expiry_cursor" if expired else "run_cursor"
    registered = "" if expired else "AND t.kind=ANY(%s::text[])"
    params = [owner_service]
    if not expired:
        params.append(list(kinds))
    # Rank only due identities. Lock the original tuple versions in fair order,
    # skipping a candidate if an immediate claim, cancellation or merge changed
    # it while ranking. Only the selected attempts need their full payloads.
    rows = connection.execute(
        f"""WITH ranked AS (
            SELECT t.version,t.kind,t.task_id,
                row_number() OVER (PARTITION BY t.kind ORDER BY
                    {"t.deadline_at," if expired else ""}
                    t.ready_at,t.created_at,t.task_id) AS turn,
                (t.kind COLLATE "C" <= s.{cursor}) AS wrapped
            FROM {_due_candidates()} JOIN {schema()}.scanner s USING(owner_service)
            WHERE {_deadline(expired)} {registered} AND {_stream_head()}
        ), due AS (
            SELECT r.kind,r.task_id,r.turn,r.wrapped FROM ranked r
            JOIN {task_table()} t ON (t.kind,t.task_id,t.ctid)=(r.kind,r.task_id,r.version)
            WHERE t.owner_service=%s AND {_due(expired)}
            ORDER BY r.turn,r.wrapped,r.kind COLLATE "C"
            LIMIT %s FOR UPDATE OF t SKIP LOCKED
        ), claimed AS (
            UPDATE {task_table()} t SET {_CLAIM_CHANGES}
            FROM due WHERE (t.kind,t.task_id)=(due.kind,due.task_id)
            RETURNING t.*
        ), rotated AS (
            UPDATE {schema()}.scanner SET {cursor}=last_pick.kind
            FROM (SELECT kind FROM due ORDER BY turn DESC,wrapped DESC,kind COLLATE "C" DESC LIMIT 1) last_pick
            WHERE owner_service=%s AND {cursor}<>last_pick.kind
        )
        SELECT claimed.* FROM claimed JOIN due USING(kind,task_id)
        ORDER BY due.turn,due.wrapped,due.kind COLLATE "C" """,
        (*params, owner_service, limit, *_lease(owner, expired, lease_seconds), owner_service),
    )
    return [row_mapping(rows, row) for row in rows.fetchall()]


_OWNED = "kind=%s AND task_id=%s AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp()"


def _identity(job):
    return (job["kind"], job["task_id"], job["lease_owner"], job["attempts"])


def owned_attempt(connection, job):
    return _row(connection.execute(f"SELECT * FROM {task_table()} WHERE {_OWNED}", _identity(job)))


def renew(connection, jobs, lease_seconds):
    attempts = [_identity(job) for job in jobs]
    if not attempts:
        return
    connection.execute(f"""
        UPDATE {task_table()} AS t SET lease_until=least(
            CASE WHEN t.state='running' THEN t.deadline_at END,clock_timestamp()+%s*interval '1 second')
        FROM unnest(%s::text[],%s::text[],%s::text[],%s::bigint[]) AS a(kind,id,owner,attempt)
        WHERE (t.kind,t.task_id,t.lease_owner,t.attempts)=(a.kind,a.id,a.owner,a.attempt)
          AND t.lease_until>clock_timestamp()""",
        (lease_seconds, *(list(column) for column in zip(*attempts))))


def renew_lease(connection, job, seconds, *, uncancelled=False, touch=False):
    condition = " AND cancel_requested_at IS NULL" if uncancelled else ""
    timestamp = ",updated_at=clock_timestamp()" if touch else ""
    return _row(connection.execute(f"""UPDATE {task_table()} SET lease_until=least(
        CASE WHEN state='running' THEN deadline_at END, clock_timestamp()+%s*interval '1 second'){timestamp}
        WHERE {_OWNED}{condition} RETURNING lease_until""", (seconds, *_identity(job))))


def update_progress(connection, job, progress, *, min_interval=0.25, force=False):
    """Sample changed progress under the attempt fence. Flush the producer's latest
    snapshot with force=True at a phase boundary, or atomically in finish(progress=...).
    """
    encoded = _object(progress)
    return bool(
        connection.execute(
            f"""UPDATE {task_table()} SET progress=%s::jsonb,updated_at=clock_timestamp()
        WHERE {_OWNED} AND progress<>%s::jsonb AND
        (%s OR progress='{{}}'::jsonb OR updated_at<=clock_timestamp()-%s*interval '1 second')""",
            (encoded, *_identity(job), encoded, force, min_interval),
        ).rowcount
    )


DEADLINE_REASON = "Business task deadline exceeded"


def expiry_reason(previous, *, reconciliation_error=None):
    """Freeze the last run error at expiry and replace only the latest cleanup failure."""
    lines = (previous or "").splitlines()
    if DEADLINE_REASON in lines:
        if reconciliation_error is None:
            return previous
        lines = lines[:lines.index(DEADLINE_REASON)]
    lines.append(DEADLINE_REASON)
    if reconciliation_error:
        lines.append(reconciliation_error)
    return "\n".join(lines)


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
            f"SELECT cancel_requested_at FROM {task_table()} WHERE {_OWNED} FOR UPDATE", _identity(job)))
        if current is None:
            return False
        if current["cancel_requested_at"] is not None:
            wait = (delay or 0) if job["cancel_requested_at"] is not None else 0
            return bool(connection.execute(
                f"""UPDATE {task_table()} SET state='queued', ended_at=NULL, lease_owner=NULL,
                    lease_until=NULL, next_attempt_at=clock_timestamp()+%s*interval '1 second',
                    updated_at=clock_timestamp(), last_error=%s WHERE {_OWNED}""",
                (wait, error, *_identity(job))).rowcount)
    target = "queued" if delay is not None else (state or ("failed" if expires else "succeeded"))
    reason = error or ("Task failed" if state == "failed" else "")
    if expires:
        previous = job.get("last_error") or ""
        reason = (expiry_reason(previous) if not reason or reason == expiry_reason(previous)
                  else expiry_reason(previous, reconciliation_error=reason))
    return bool(
        connection.execute(
            f"""UPDATE {task_table()} SET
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
FINAL_STATES = ("succeeded", "cancelled", "failed")
NOW = object()
WAKE = object()
DEADLINE = object()
_FIELDS = {"created_at", "updated_at", "next_attempt_at", "deadline_at", "ended_at",
           "last_error", "subject", "actor", "order_key", "merge_key"}
_JSON_FIELDS = {"payload", "progress", "result_ref"}


@dataclass(frozen=True, kw_only=True)
class Match:
    """Conditions checked atomically by the owner write."""
    subjects: tuple | list | set | None = None
    order_key: str | None = None
    states: tuple | None = None
    attempts: int | None = None
    unexpired: bool = False
    admitted_here: bool = False
    actor: str | None = None
    attempt: dict | None = None
    uncancelled: bool = False
    missing: tuple | None = None
    present: tuple | None = None
    payload_contains: dict | None = None
    unless_progress: dict | None = None
    last_error: str | None = None


def lock_attempt(connection, attempt, *, state=None, unexpired=False, uncancelled=False):
    """Keep an eligible attempt fenced through the caller's business transaction."""
    _transaction(connection)
    match = Match(attempt=attempt, states=(state,) if state else None,
                  unexpired=unexpired, uncancelled=uncancelled)
    where, keys = _report_scope(attempt["kind"], attempt["task_id"], match)
    return bool(connection.execute(
        f"SELECT 1 FROM {task_table()} WHERE {' AND '.join(where)} FOR UPDATE", keys
    ).fetchone())


def locked_task(connection, kind, task_id, *, match=Match()):
    """Read the exact owner generation under a write lock in the caller’s transaction."""
    _transaction(connection)
    where, keys = _report_scope(kind, task_id, match)
    return _row(connection.execute(
        f"SELECT * FROM {task_table()} WHERE {' AND '.join(where)} FOR UPDATE", keys))


def record(connection, kind, task_id=None, *, match=Match(), values=None, merge=None,
           remove=None, terminal=None, cancelled_at=None, touch=True, finished_at=None, requeue=False):
    """Apply an owner's observations atomically to an exact task or a scoped set.

    JSON patches merge with the current value under the row lock. Terminal
    reports release the lease and preserve the first end time by default.
    Match conditions are tested by the write, including after lock contention.
    """
    _transaction(connection)
    where, keys = _report_scope(kind, task_id, match)
    updates, args = _report_fields(values, merge, remove, terminal, cancelled_at, touch, finished_at)
    if requeue:
        if terminal or not match.attempt:
            raise ValueError("Requeuing requires a live attempt")
        updates.extend(("state='queued'", "lease_owner=NULL", "lease_until=NULL", "ended_at=NULL"))
    return connection.execute(f"UPDATE {task_table()} SET {', '.join(updates)} WHERE {' AND '.join(where)}",
                              (*args, *keys)).rowcount


def _report_scope(kind, task_id, match):
    if all(x is None for x in (task_id, match.subjects, match.order_key, match.actor)):
        raise ValueError("Task write requires an identity or scope")
    where = ["owner_service=%s"]
    keys = [declaration(kind).owner_service]
    if match.attempt is None:
        where.append("kind=%s")
        keys.append(kind)
    else:
        if (kind, task_id) != (match.attempt["kind"], match.attempt["task_id"]):
            raise ValueError("Task attempt identity mismatch")
        where.append(_OWNED)
        keys.extend(_identity(match.attempt))
        task_id = None  # Already matched by the attempt fence.
    for name, value in (("task_id", task_id), ("order_key", match.order_key), ("actor", match.actor),
                        ("last_error", match.last_error), ("attempts", match.attempts)):
        if value is not None:
            where.append(f"{name}=%s")
            keys.append(value)
    for name, choices in (("subject", match.subjects), ("state", match.states)):
        if choices is not None:
            where.append(f"{name}=ANY(%s)")
            keys.append(list(choices))
    if match.admitted_here:
        where.extend(("state='queued'", "attempts=0", "xmin=pg_current_xact_id()::xid"))
    if match.unexpired:
        where.append("deadline_at>clock_timestamp()")
    if match.uncancelled:
        where.append("cancel_requested_at IS NULL")
    if match.payload_contains is not None:
        where.append("payload @> %s::jsonb")
        keys.append(_object(match.payload_contains))
    if match.unless_progress is not None:
        where.append("NOT progress @> %s::jsonb")
        keys.append(_object(match.unless_progress))
    for field, condition in ((match.missing, "NOT "), (match.present, "")):
        if field:
            column, key = field
            if column not in _JSON_FIELDS:
                raise ValueError("Expected a task JSON field")
            where.append(f"{condition}jsonb_exists({column}, %s)")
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
        elif isinstance(value, timedelta) and column == "next_attempt_at":
            updates.append("next_attempt_at=least(deadline_at, clock_timestamp()+%s)")
            args.append(value)
        elif value is WAKE and column == "next_attempt_at":
            updates.append("next_attempt_at=least(next_attempt_at,clock_timestamp())")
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
    return connection.execute(f"""WITH requested AS (
            SELECT kind, task_id FROM {task_table()} WHERE {_default_cancellations()}
            ORDER BY cancel_requested_at,kind,task_id LIMIT %s FOR UPDATE SKIP LOCKED)
        UPDATE {task_table()} t SET state='cancelled',ended_at=clock_timestamp(),updated_at=clock_timestamp(),
            lease_owner=NULL,lease_until=NULL FROM requested r WHERE (t.kind,t.task_id)=(r.kind,r.task_id)""",
        (owner_service, list(handled_kinds), limit)).rowcount


def acquire_lease(connection, kind, task_id, lease_id, seconds, progress):
    """Acquire an owner-selected task with a fresh, per-acquisition lease ID."""
    _transaction(connection)
    if not lease_id or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("A lease requires an identity and positive duration")
    row = _row(connection.execute(f"""UPDATE {task_table()} SET state='running',lease_owner=%s,
        lease_until=least(deadline_at,clock_timestamp()+%s*interval '1 second'),
        updated_at=now(),progress=%s::jsonb WHERE kind=%s AND task_id=%s AND owner_service=%s
        AND deadline_at>clock_timestamp() AND cancel_requested_at IS NULL
        AND (state='queued' OR (state='running' AND lease_until<=clock_timestamp())) RETURNING lease_until""",
        (lease_id, seconds, _object(progress), kind, task_id, declaration(kind).owner_service)))
    return row["lease_until"] if row is not None else None
