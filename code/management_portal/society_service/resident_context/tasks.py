"""Resident summary handoffs on the SocietyService task rows."""

from secrets import token_hex

from psycopg.types.json import Jsonb
from management_common.portal.database import _database_schema
from management_common.tasks import store as tasks

SUMMARY = "resident-summary"
EMBEDDING = "resident-embedding"
ACTIVE = "('queued','running','expiring')"


def table():
    return f'"{_database_schema("business_tasks")}".tasks'


def latest(connection, kind, resident, *, lock=False):
    return connection.execute(
        f"SELECT * FROM {table()} WHERE kind=%s AND subject=%s ORDER BY created_at DESC,task_id DESC "
        "LIMIT 1" + (" FOR UPDATE" if lock else ""),
        (kind, resident),
    ).fetchone()


def step(row):
    if row["state"] == "failed":
        return "failed"
    if row["state"] == "running":
        return "claimed" if row["progress"].get("claim_id") else "preparing"
    if row["state"] == "queued":
        return (
            "ready"
            if row["payload"].get("evidence")
            else ("retry" if row["last_error"] else "queued")
        )
    return row["state"]


def project(row):
    return {
        **dict(row),
        **row["payload"],
        "status": step(row),
        "resident_id": row["subject"],
        "claimed_by": row["lease_owner"],
        "evidence_json": row["payload"].get("evidence", {}),
        "available_at": row["next_attempt_at"],
    }


def enqueue_summary(
    connection, resident, mode, reason, available_at, revive_failed=False, actor=""
):
    # Concurrent catalog, manual and reconciliation requests see the same generation.
    connection.execute(
        "SELECT resident_id FROM residents WHERE resident_id=%s FOR UPDATE", (resident,)
    )
    row = latest(connection, SUMMARY, resident, lock=True)
    manual = reason.startswith("manual:")
    if row:
        phase = step(row)
        if (
            phase in ("preparing", "claimed", "expiring")
            or phase == "failed"
            and not (manual or revive_failed)
        ):
            return
        if row["state"] == "queued":
            mode = "full" if "full" in (row["payload"]["mode"], mode) else mode
            if phase == "retry" and not manual:
                return
            if (
                phase == "queued"
                and row["payload"]["mode"] == mode
                and not manual
                and row["payload"]["reason"] == reason
            ):
                return
            cancel(
                connection, SUMMARY, [resident], "replaced by updated summary request"
            )
    task_id = f"{resident}:{token_hex(12)}"
    tasks.enqueue(
        connection,
        kind=SUMMARY,
        task_id=task_id,
        subject=resident,
        actor=actor,
        payload={"resident_id": resident, "mode": mode, "reason": reason[:300]},
    )
    connection.execute(
        f"UPDATE {table()} SET next_attempt_at=%s WHERE kind=%s AND task_id=%s",
        (available_at, SUMMARY, task_id),
    )


def cancel(connection, kind, residents, reason):
    return connection.execute(
        f"""UPDATE {table()} SET state='cancelled',cancel_requested_at=now(),ended_at=now(),
            updated_at=now(),last_error=%s,lease_owner=NULL,lease_until=NULL
            WHERE kind=%s AND subject=ANY(%s) AND state IN {ACTIVE}""",
        (reason, kind, residents),
    ).rowcount


def claim_ready(connection, holder, limit, lease_seconds, evidence_budget):
    rows = connection.execute(
        f"""SELECT t.task_id,t.subject,t.payload,t.attempts,r.title,r.lineage_id,
                   length((t.payload->'evidence')::text) AS evidence_chars
            FROM {table()} t JOIN residents r ON r.resident_id=t.subject
            WHERE t.kind=%s AND t.deadline_at>clock_timestamp() AND t.cancel_requested_at IS NULL
              AND (t.state='queued' OR (t.state='running' AND t.lease_until<=clock_timestamp()))
              AND t.payload ? 'evidence' AND r.active AND r.global_summary_managed
            ORDER BY (t.payload->>'reason' LIKE 'manual:%%') DESC,
                     (t.payload->>'mode'='full') DESC,t.created_at,t.task_id
            LIMIT %s FOR UPDATE OF t SKIP LOCKED""",
        (SUMMARY, limit),
    ).fetchall()
    claimed = []
    size = 0
    for row in rows:
        if claimed and size + row["evidence_chars"] > evidence_budget:
            break
        size += row["evidence_chars"]
        claim = "summary_claim_" + token_hex(12)
        lease = connection.execute(
            f"""UPDATE {table()} SET state='running',lease_owner=%s,
                lease_until=least(deadline_at,clock_timestamp()+%s*interval '1 second'),
                updated_at=now(), progress=%s WHERE kind=%s AND task_id=%s RETURNING lease_until""",
            (
                holder,
                lease_seconds,
                Jsonb({"step": "claimed", "claim_id": claim}),
                SUMMARY,
                row["task_id"],
            ),
        ).fetchone()["lease_until"]
        payload = row["payload"]
        claimed.append(
            {
                "claim_id": claim,
                "resident_id": row["subject"],
                "title": row["title"],
                "lineage_id": row["lineage_id"],
                "mode": payload["mode"],
                "reason": payload["reason"],
                "attempt": row["attempts"],
                "evidence_chars": row["evidence_chars"],
                "lease_until": lease.isoformat(),
                "input": payload["evidence"].get("input", {}),
            }
        )
    return claimed


def held_claim(connection, claim, holder, *, lock=False):
    row = connection.execute(
        f"""SELECT * FROM {table()} WHERE kind=%s AND state='running' AND progress->>'claim_id'=%s
            AND cancel_requested_at IS NULL AND least(lease_until,deadline_at)>clock_timestamp()"""
        + (" FOR UPDATE" if lock else ""),
        (SUMMARY, claim),
    ).fetchone()
    if not row:
        raise KeyError("没有这个摘要认领，或认领已过期被收回")
    if row["lease_owner"] != holder:
        raise PermissionError("这个摘要认领属于另一个 Resident")
    return project(row)


def renew_claim(connection, claim, holder, seconds):
    row = held_claim(connection, claim, holder, lock=True)
    renewed = connection.execute(
        f"""UPDATE {table()} SET lease_until=least(deadline_at,clock_timestamp()+%s*interval '1 second'),
            updated_at=clock_timestamp() WHERE kind=%s AND task_id=%s AND lease_until>clock_timestamp()
            RETURNING lease_until""",
        (seconds, SUMMARY, row["task_id"]),
    ).fetchone()
    if not renewed:
        raise KeyError("摘要认领已过期")
    return {
        "claim_id": claim,
        "resident_id": row["resident_id"],
        "lease_until": renewed["lease_until"].isoformat(),
    }


def transition(
    connection,
    job,
    *,
    state,
    step_name,
    evidence=None,
    error="",
    next_at=None,
    failed_source="",
    result=None,
):
    # Both scanner attempts and Resident submissions are fenced on the same row.
    payload = {"failed_source": failed_source}
    if evidence is not None:
        payload["evidence"] = evidence
    return (
        connection.execute(
            f"""UPDATE {table()} SET state=%s,progress=%s,payload=(CASE WHEN %s THEN payload ELSE payload-'evidence' END) || %s,
            updated_at=now(),ended_at=CASE WHEN %s IN ('failed','succeeded') THEN now() END,
            result_ref=%s, last_error=%s,lease_until=NULL,lease_owner=NULL,
            next_attempt_at=coalesce(%s::timestamptz,deadline_at)
            WHERE kind=%s AND task_id=%s AND state='running' AND lease_owner=%s AND attempts=%s
              AND least(deadline_at,lease_until)>clock_timestamp() AND cancel_requested_at IS NULL""",
            (
                state,
                Jsonb({"step": step_name}),
                state in ("succeeded", "failed"),
                Jsonb(payload),
                state,
                Jsonb(result or {}),
                error,
                next_at,
                SUMMARY,
                job["task_id"],
                job["lease_owner"],
                job["attempts"],
            ),
        ).rowcount
        == 1
    )
