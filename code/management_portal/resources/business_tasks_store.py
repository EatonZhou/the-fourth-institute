"""Durable Web business jobs. Only ResourceService installation performs DDL."""
from __future__ import annotations

import json
from datetime import datetime

from management_common.portal.database import _database_schema, portal_database


_DDL = """
CREATE TABLE IF NOT EXISTS tasks (
    kind text NOT NULL,
    task_id text NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    deadline_at timestamptz NOT NULL,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'expiring', 'succeeded', 'failed')),
    next_attempt_at timestamptz NOT NULL,
    lease_owner text,
    lease_until timestamptz,
    attempts bigint NOT NULL DEFAULT 0,
    last_error text NOT NULL DEFAULT '',
    PRIMARY KEY (kind, task_id),
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL)),
    CHECK (state <> 'running' OR lease_owner IS NOT NULL),
    CHECK (state IN ('running','expiring') OR lease_owner IS NULL)
);
CREATE INDEX IF NOT EXISTS tasks_due ON tasks (COALESCE(lease_until, next_attempt_at), kind, task_id)
    WHERE state IN ('queued','running','expiring');
CREATE INDEX IF NOT EXISTS tasks_deadline ON tasks (deadline_at, COALESCE(lease_until, next_attempt_at), kind, task_id)
    WHERE state IN ('queued','running','expiring');
CREATE TABLE IF NOT EXISTS scanner (
    singleton boolean PRIMARY KEY CHECK (singleton),
    owner text,
    lease_until timestamptz
);
INSERT INTO scanner (singleton) VALUES (true) ON CONFLICT DO NOTHING;
"""


def database():
    return portal_database(schema="business_tasks")


def install():
    with database().install_schema() as connection:
        connection.executescript(_DDL)


_CREDENTIAL_FIELDS = frozenset({
    "authorization", "cookie", "password", "api_key", "private_key", "client_secret",
    "credentials", "bearer", "token", "bearer_token", "access_token", "refresh_token",
})


def _check_payload(value):
    if isinstance(value, dict):
        for name, item in value.items():
            if not isinstance(name, str) or name.casefold().replace("-", "_") in _CREDENTIAL_FIELDS:
                raise ValueError("Business task payload requires named business facts without credentials")
            _check_payload(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_payload(item)


def enqueue(connection, *, kind: str, task_id: str, payload: dict, deadline_at: datetime) -> bool:
    """Insert on the caller's domain transaction. Return False for an existing job.

    One (kind, task_id) names one immutable invocation, including after completion.
    Producers construct payload from durable IDs and business facts only. Never pass
    request parameters wholesale, credentials, or an authenticated execution context.
    """
    if not isinstance(kind, str) or not kind.strip() or not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("Business task kind and task_id are required")
    if not isinstance(deadline_at, datetime) or deadline_at.utcoffset() is None:
        raise ValueError("Business task deadline_at requires a timezone")
    if not isinstance(payload, dict):
        raise TypeError("Business task payload must be a JSON object")
    raw = getattr(connection, "raw", connection)
    if getattr(raw, "autocommit", False) is True:
        from psycopg.pq import TransactionStatus
        if raw.info.transaction_status == TransactionStatus.IDLE:
            raise ValueError("Business task admission requires a domain transaction")
    _check_payload(payload)
    schema = _database_schema("business_tasks")
    encoded = json.dumps(payload, allow_nan=False)
    inserted = connection.execute(
        f'''INSERT INTO "{schema}".tasks (kind, task_id, payload, deadline_at, next_attempt_at)
            VALUES (%s, %s, %s::jsonb, %s, least(now(), %s))
            ON CONFLICT (kind, task_id) DO NOTHING''',
        (kind, task_id, encoded, deadline_at, deadline_at),
    ).rowcount
    if inserted:
        return True
    matching = connection.execute(
        f'''SELECT 1 FROM "{schema}".tasks WHERE kind=%s AND task_id=%s AND payload=%s::jsonb''',
        (kind, task_id, encoded),
    ).fetchone()
    if not matching:
        raise ValueError("Business task identity reused with different business facts")
    return False


def elect(connection, owner, seconds):
    """Hold the scanner row through the claim transaction, fencing other scanners."""
    return connection.execute(
        """UPDATE scanner SET owner=%s, lease_until=now()+%s*interval '1 second'
           WHERE singleton AND (owner=%s OR owner IS NULL OR lease_until<=now())
           RETURNING singleton""", (owner, seconds, owner),
    ).fetchone() is not None


def release_scanner(connection, owner):
    connection.execute("UPDATE scanner SET owner=NULL, lease_until=NULL WHERE owner=%s", (owner,))


def claim(connection, owner, kinds, *, expired, limit, lease_seconds):
    if not limit:
        return []
    deadline_condition = "deadline_at <= now()" if expired else "deadline_at > now()"
    state = "expiring" if expired else "running"
    order = "coalesce(lease_until, next_attempt_at), kind, task_id"
    if expired:
        order = "deadline_at, " + order
    lease_end = "now() + %s * interval '1 second'"
    if not expired:
        lease_end = f"least(deadline_at, {lease_end})"
    rows = connection.execute(
        f"""WITH due AS (
                SELECT kind, task_id FROM tasks
                WHERE state IN ('queued','running','expiring')
                    AND coalesce(lease_until, next_attempt_at) <= now()
                    AND {deadline_condition} AND kind=ANY(%s)
                ORDER BY {order}
                LIMIT %s FOR UPDATE SKIP LOCKED
            )
            UPDATE tasks t SET state=%s, lease_owner=%s, lease_until={lease_end}, attempts=attempts+1
            FROM due WHERE (t.kind, t.task_id)=(due.kind, due.task_id)
            RETURNING t.kind,t.task_id,t.payload,t.state,t.lease_owner,t.attempts""",
        (list(kinds), limit, state, owner, lease_seconds),
    )
    return [dict(row) for row in rows]


def _identity(job):
    return (job["kind"], job["task_id"], job["lease_owner"], job["attempts"])


_OWNED = "kind=%s AND task_id=%s AND lease_owner=%s AND attempts=%s AND lease_until>clock_timestamp()"


def renew(connection, jobs, lease_seconds):
    connection.executemany(
        f"""UPDATE tasks SET lease_until=least(
                CASE WHEN state='running' THEN deadline_at END, now()+%s*interval '1 second')
            WHERE {_OWNED}""",
        [(lease_seconds, *_identity(job)) for job in jobs],
    )


def finish(connection, job, *, delay=None, error=""):
    expired = job["state"] == "expiring"
    if delay is None:
        state = "failed" if expired else "succeeded"
    else:
        state = "expiring" if expired else "queued"
    connection.execute(
        f"""UPDATE tasks SET state=%s, lease_owner=NULL, lease_until=NULL, last_error=%s,
                next_attempt_at=least(CASE WHEN %s THEN deadline_at END,
                                      now()+%s*interval '1 second')
            WHERE {_OWNED}""",
        (state, error, not expired, delay or 0, *_identity(job)),
    )
