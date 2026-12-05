"""Ordered provider acceptance timeouts. Only bounded public diagnostics cross to Lineage."""
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from functools import lru_cache
from datetime import timedelta

from management_common.tasks import store

from management_common.database.time import iso_time
from management_common.domain_database import DomainDatabase

EVENT = "provider.validation_timed_out"
TASK_KIND = "provider.validation_deadline"


@lru_cache(maxsize=8)
def _domain(dsn, namespace):
    return DomainDatabase("provider_validation", "acceptance", """
        CREATE TABLE IF NOT EXISTS timeouts (
            sequence BIGSERIAL PRIMARY KEY, provider TEXT NOT NULL, candidate TEXT NOT NULL,
            stage TEXT NOT NULL, limit_seconds INTEGER NOT NULL, expired_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
    """)


def domain():
    return _domain(portal_database_url(), configuration().database_namespace)


def register(attempt_id, provider, candidate, limit_seconds):
    with domain().transaction() as connection:
        now = connection.execute("SELECT clock_timestamp() AS ts").fetchone()["ts"]
        deadline = now + timedelta(seconds=limit_seconds)
        if store.enqueue(connection, kind=TASK_KIND, task_id=str(attempt_id), subject=provider,
                         payload={"provider": provider, "candidate": candidate, "limit_seconds": limit_seconds},
                         deadline_at=deadline):
            connection.execute(f"""UPDATE {store.schema()}.tasks SET next_attempt_at=deadline_at,
                    progress='{{"stage":"setup"}}'::jsonb WHERE kind=%s AND task_id=%s""",
                               (TASK_KIND, str(attempt_id)))


def set_validation_stage(attempt_id, stage):
    with domain().transaction() as connection:
        connection.execute(f"""UPDATE {store.schema()}.tasks
            SET progress=jsonb_build_object('stage',%s::text), updated_at=clock_timestamp()
            WHERE kind=%s AND task_id=%s AND state='queued' AND deadline_at>clock_timestamp()""",
                           (stage, TASK_KIND, str(attempt_id)))


def finish_validation(attempt_id):
    # A late worker cannot withdraw the timeout fact the scanner owes.
    with domain().transaction() as connection:
        connection.execute(f"""UPDATE {store.schema()}.tasks
            SET state='succeeded', ended_at=clock_timestamp(), updated_at=clock_timestamp()
            WHERE kind=%s AND task_id=%s AND state='queued' AND deadline_at>clock_timestamp()""",
                           (TASK_KIND, str(attempt_id)))


def wait_for_deadline(task_id, payload):
    claim = store.current_attempt()
    return max(0.01, (claim["deadline_at"] - claim["updated_at"]).total_seconds())


def expire(task_id, payload, reason):
    """Record the ordered fact and acknowledge its original claim in one transaction."""
    claim = store.current_attempt()
    if not claim or (claim["kind"], claim["task_id"], claim["state"]) != (TASK_KIND, task_id, "expiring"):
        raise RuntimeError("Missing provider timeout expiry claim")
    with domain().transaction("append") as connection:
        row = connection.execute(f"""SELECT progress,deadline_at,cancel_requested_at FROM {store.schema()}.tasks
                 WHERE kind=%s AND task_id=%s FOR UPDATE""", (TASK_KIND, task_id)).fetchone()
        if row is None or row["cancel_requested_at"] is not None or not store.finish(
                connection, claim, state="failed", error=reason):
            return False
        connection.execute("""
            INSERT INTO timeouts(provider,candidate,stage,limit_seconds,expired_at)
            VALUES(%s,%s,%s,%s,%s)""", (payload["provider"], payload["candidate"],
            row["progress"].get("stage", "setup"), payload["limit_seconds"], row["deadline_at"]))
    return True


def record(provider, candidate, stage, limit_seconds):
    with domain().transaction("append") as connection:
        connection.execute("INSERT INTO timeouts (provider,candidate,stage,limit_seconds) VALUES (%s,%s,%s,%s)",
                           (provider, candidate, stage, limit_seconds))


def latest_sequence():
    with domain().read() as connection:
        return connection.execute("SELECT COALESCE(MAX(sequence),0) AS latest FROM timeouts").fetchone()["latest"]


def after(sequence):
    with domain().read() as connection:
        rows = connection.execute("SELECT * FROM timeouts WHERE sequence>%s ORDER BY sequence LIMIT 100",
                                  (sequence,)).fetchall()
    return [{**dict(row), "expired_at": iso_time(row["expired_at"])} for row in rows]
