"""Project summary and extraction attempts from the shared task history."""

from psycopg.types.json import Jsonb

from management_common.database.time import epoch_seconds
from management_common.tasks.attempts import current_attempt
from . import job_records, state_store


def records(paper, kind="", identity="", *, newest_first=True, latest_assets=False):
    query = f"""SELECT kind,task_id,state,payload,progress,actor,subject,created_at,updated_at,
        ended_at,last_error FROM {job_records.tasks()} WHERE subject=%s AND kind=ANY(%s)"""
    kinds = ["paper-" + kind] if kind else ["paper-assets", "paper-summary"]
    args = [paper, kinds]
    if identity:
        query += " AND COALESCE(payload->>'job_id',task_id)=%s"
        args.append(identity)
    order = "DESC" if newest_first else "ASC"
    if latest_assets:
        query += """ ORDER BY COALESCE((payload->>'created_at_ns')::numeric,
            extract(epoch FROM created_at)*1000000000) DESC,COALESCE(payload->>'job_id',task_id) DESC,
            COALESCE((payload->>'attempt')::int,0) DESC"""
    else:
        query += f" ORDER BY created_at {order},task_id {order}"
    if identity or latest_assets:
        query += " LIMIT 1"
    with state_store.database().read() as db:
        rows = db.execute(query, args).fetchall()
    for row in rows:
        facts, progress = row["payload"], row["progress"]
        job = dict(facts.get("run_data") or {})
        for key in ("attempt", "created_at_ns", "retry_of"):
            if key in facts:
                job[key] = facts[key]
        kind = row["kind"].removeprefix("paper-")
        if kind == "summary" and "run_data" not in facts and not facts.get("legacy"):
            from .summary_input import new_input

            job["summary_input"] = new_input()
        if kind == "assets" and facts.get("attempt"):
            job["attempt_id"] = job.get("attempt_id") or facts.get("attempt_id") or row["task_id"]
        state = row["state"]
        status = {"succeeded": "done", "failed": "error", "expiring": "running"}.get(
            state, state
        )
        if status == "done" and (
            job.get("skipped") or progress.get("step") == "skipped"
        ):
            status = "skipped"
        yield {
            **job,
            "paper_id": paper,
            "kind": kind,
            "job_id": facts.get("job_id", row["task_id"]),
            "updated_at": epoch_seconds(row["updated_at"]),
            "queued_at": epoch_seconds(row["created_at"]),
            "status": status,
            "actor": row["actor"],
            "step": progress.get("step", status),
            "finished_at": epoch_seconds(row["ended_at"]) if row["ended_at"] else None,
            "error": row["last_error"],
            "durable_task": not facts.get("legacy"),
        }


RUN_FIELDS = {
    "job_id",
    "paper_id",
    "kind",
    "status",
    "error",
    "actor",
    "step",
    "progress",
    "queued_at",
    "updated_at",
    "finished_at",
    "durable_task",
    "attempt",
    "created_at_ns",
    "retry_of",
}


def save(paper, job):
    from .task_queue import enqueue

    kind, job_id = job["kind"], job["job_id"]
    identity = job.get("attempt_id") or job_id
    attempt = current_attempt()
    if attempt:
        identity = attempt["task_id"]
        if attempt["kind"] != "paper-" + kind:
            raise ValueError("Wrong Paper run kind")
    with state_store.database().transaction() as db:
        if attempt:
            job_records.lock_attempt(db, attempt)
        old = db.execute(
            f"SELECT subject,payload FROM {job_records.tasks()} WHERE kind=%s AND task_id=%s FOR UPDATE",
            ("paper-" + kind, identity),
        ).fetchone()
        if old:
            if (
                old["subject"] != paper
                or old["payload"].get("job_id", identity) != job_id
            ):
                raise ValueError("Paper run identity reused")
        else:
            facts = {"paper_id": paper, "job_id": job_id, "legacy": True}
            for key in ("created_at_ns", "attempt", "retry_of"):
                if key in job:
                    facts[key] = job[key]
            enqueue(
                kind,
                identity,
                facts,
                subject=paper,
                actor=job.get("actor", ""),
                connection=db,
            )
        data = {key: value for key, value in job.items() if key not in RUN_FIELDS}
        if job.get("status") == "skipped":
            data["skipped"] = True
        db.execute(
            f"""UPDATE {job_records.tasks()} SET payload=jsonb_set(payload,'{{run_data}}',%s)
            WHERE kind=%s AND task_id=%s""",
            (Jsonb(data), "paper-" + kind, identity),
        )
        patch = dict(job)
        if patch.get("finished_at"):
            patch["updated_at"] = patch["finished_at"]
        if not old and job.get("queued_at"):
            patch["created_at"] = job["queued_at"]
        job_records.change(db, kind, identity, patch)
