"""Offline conversion for native runs, service invocations and distribution runs.

The caller owns the stopped-writer transaction. An existing incompatible task
identity or an unknown old status aborts the transaction before legacy DDL.
"""

from datetime import timedelta

from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_portal.distribution import tasks as release
from management_portal.distribution.store import STATES
from management_portal.society_service import service_invocation_tasks as invocation
from management_portal.society_service.script_runs import tasks as script


def legacy_columns(c, domain, table, columns):
    rows = c.execute(
        """SELECT column_name FROM information_schema.columns
                        WHERE table_schema=%s AND table_name=%s AND column_name=ANY(%s)""",
        (_database_schema(domain), table, list(columns)),
    ).fetchall()
    present = {row["column_name"] for row in rows}
    if present and present != set(columns):
        raise ValueError(f"Incomplete legacy column set on {domain}.{table}: {sorted(present)}")
    return bool(present)


def migrate(connection):
    with connection.transaction():
        _migrate(connection)


def _migrate(c):
    now = c.execute("SELECT now() AS now").fetchone()["now"]
    tasks = script.table()
    scripts = f'"{_database_schema("script_runs")}"'
    releases = f'"{_database_schema("distribution")}".runs'
    inv = f'"{_database_schema("service_invocations")}"'

    def insert(
        kind,
        task_id,
        *,
        owner,
        subject,
        actor,
        state,
        step,
        deadline,
        created=now,
        updated=now,
        ended=None,
        cancel=None,
        next_at=now,
        error="",
        payload=None,
        result=None,
    ):
        # An identity collision with a different operation must stop conversion.
        c.execute(
            f"""INSERT INTO {tasks} (kind,task_id,owner_service,subject,actor,state,progress,
            deadline_at,created_at,updated_at,ended_at,cancel_requested_at,next_attempt_at,last_error,
            payload,result_ref) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                kind,
                task_id,
                owner,
                subject or "",
                actor or "",
                state,
                Jsonb({"step": step} if step else {}),
                deadline,
                created,
                updated,
                ended,
                cancel,
                next_at,
                error,
                Jsonb(payload or {}),
                Jsonb(result or {}),
            ),
        )

    script_fields = ("status", "started_at", "finished_at", "cancel_requested", "notified")
    if legacy_columns(c, "script_runs", "runs", script_fields):
        for row in c.execute(f"""SELECT script_run_id,lineage_id,caller_id,timeout_seconds,error_code,
                            started_at,finished_at,status,cancel_requested,notified FROM {scripts}.runs"""):
            identifier = row["script_run_id"]
            status = row["status"]
            if status not in script.TERMINAL | {"running"}:
                raise ValueError(f"Unknown script run status for {identifier}: {status}")
            started = row["started_at"] or now
            ended = (row["finished_at"] or now) if status in script.TERMINAL else None
            if status == "running" and row["finished_at"]:
                raise ValueError(f"Running script {identifier} has a finish time")
            key = dict(
                task_id=identifier,
                owner="SocietyService",
                subject=row["lineage_id"] or identifier,
                actor=row["caller_id"],
            )
            timeout = row["timeout_seconds"]
            deadline = script.observation_deadline(now if timeout is None else started, timeout)
            state = {"running": "queued", "timed_out": "failed", "lost": "failed"}.get(status, status)
            insert(
                script.RUN,
                **key,
                state=state,
                step=status,
                deadline=deadline,
                created=started,
                updated=ended or started,
                ended=ended,
                cancel=(ended or now) if row["cancel_requested"] else None,
                result={"script_run_id": identifier},
                error=row["error_code"] or ("Script " + status if state == "failed" else ""),
            )
            if ended:
                sent = bool(row["notified"])
                insert(
                    script.DELIVERY,
                    **key,
                    state="succeeded" if sent else "queued",
                    step=None,
                    deadline=ended + timedelta(days=7),
                    created=ended,
                    updated=ended,
                    ended=ended if sent else None,
                )
                insert(
                    script.RETENTION,
                    **key,
                    state="queued",
                    step=None,
                    deadline=ended + timedelta(days=67),
                    created=ended,
                    updated=ended,
                    next_at=ended + timedelta(days=script.ARTIFACT_DAYS),
                )
        _check_join(c, f"{scripts}.runs", "script_run_id", script.RUN)
        _drop(c, f"{scripts}.runs", script_fields)
        c.execute(f"DROP TABLE IF EXISTS {scripts}.worker_lease")

    if legacy_columns(c, "distribution", "runs", ("state", "created_at", "updated_at")):
        for row in c.execute(
            f"SELECT run_id,actor,config_id,state,result,created_at,updated_at FROM {releases}"
        ):
            identifier, step = row["run_id"], row["state"]
            if step not in STATES:
                raise ValueError(f"Unknown release state for {identifier}: {step}")
            state = (
                step
                if step in {"failed", "succeeded"}
                else "failed"
                if step == "needs_configuration"
                else "queued"
            )
            error = ""
            if state == "failed":
                error = (
                    "Responsible Resident must correct configuration"
                    if step == "needs_configuration"
                    else str(
                        row["result"].get("error") or row["result"].get("reason") or "Distribution run failed"
                    )
                )
            insert(
                release.KIND,
                identifier,
                owner="Web",
                subject=row["config_id"] or identifier,
                actor=row["actor"],
                state=state,
                step=step,
                created=row["created_at"],
                updated=row["updated_at"],
                ended=row["updated_at"] if step in release.TERMINALS else None,
                deadline=row["created_at"] + timedelta(days=7),
                result={"run_id": identifier},
                payload={"run_id": identifier},
                error=error,
            )
        _check_join(c, releases, "run_id", release.KIND)
        c.execute(f"ALTER TABLE {releases} ADD COLUMN task_id text")
        c.execute(f"UPDATE {releases} SET task_id=run_id")
        c.execute(f"ALTER TABLE {releases} ALTER COLUMN task_id SET NOT NULL")
        _drop(c, releases, ("state", "created_at", "updated_at"))

    if legacy_columns(c, "service_invocations", "service_invocations", ("status", "cancel_requested")):
        rows = c.execute(f"""SELECT i.actor,i.surface,i.search_id,i.generation,i.status,i.cancel_requested,i.batches_json,
                                  f.reason FROM {inv}.service_invocations i LEFT JOIN {inv}.service_run_fences f
                                  USING(actor,surface,search_id,generation)""")
        for row in rows:
            key = tuple(row[k] for k in ("actor", "surface", "search_id", "generation"))
            step = row["reason"] or row["status"]
            state = invocation.OUTCOME.get(step)
            if state is None and step not in {"prepared", "dispatching", "queued", "running"}:
                raise ValueError(f"Unknown service invocation step for {key}: {step}")
            cancelled = row["cancel_requested"] or step in {"deleted", "cancelled", "superseded"}
            # The legacy relation has no timestamps. Its generation and membership
            # are authoritative; the only available time is the conversion instant.
            insert(
                invocation.KIND,
                invocation.identifier(key),
                owner="SocietyService",
                subject=key[2],
                actor=key[0],
                state=state or "queued",
                step=step,
                deadline=now + timedelta(days=7),
                ended=now if state else None,
                cancel=now if cancelled else None,
                payload=invocation.payload(key),
                result={"search_id": key[2], "surface": key[1], "generation": key[3]},
                error="Service invocation failed" if state == "failed" else "",
            )
            if row["reason"]:
                invocation.enqueue_cancellations(c, key, {"batches": row["batches_json"]})
        _drop(c, f"{inv}.service_invocations", ("status", "cancel_requested"))


def _check_join(c, source, primary_key, kind):
    missing = c.execute(
        f"""SELECT s.{primary_key} FROM {source} s LEFT JOIN {script.table()} t
                     ON t.kind=%s AND t.task_id=s.{primary_key} WHERE t.task_id IS NULL LIMIT 1""",
        (kind,),
    ).fetchone()
    if missing:
        raise RuntimeError(f"Missing converted {kind} task: {missing[primary_key]}")


def _drop(c, source, fields):
    c.execute(f"ALTER TABLE {source} " + ", ".join("DROP COLUMN " + name for name in fields))
