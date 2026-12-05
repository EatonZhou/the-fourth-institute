"""Resident summary handoffs on the SocietyService task rows."""

from secrets import token_hex

from management_common.tasks.schema import task_table as table
from management_common.tasks import store as tasks

SUMMARY = "resident-summary"
ACTIVE = "('queued','running','expiring')"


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
        "claimed_by": row["progress"].get("holder", row["lease_owner"]),
        "evidence_json": row["payload"].get("evidence", {}),
        "available_at": row["next_attempt_at"],
    }


def enqueue_summary(
    connection, resident, mode, reason, available_at, revive_failed=False, actor=""
):
    # Concurrent catalog, manual and reconciliation requests see the same generation.
    if not connection.execute(
        "SELECT resident_id FROM residents WHERE resident_id=%s AND active FOR UPDATE", (resident,)
    ).fetchone():
        return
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
    tasks.record(connection, SUMMARY, task_id, values={"next_attempt_at": available_at}, touch=False)


def cancel(connection, kind, residents, reason):
    return tasks.record(connection, kind, match=tasks.Match(subjects=residents, states=tasks.OPEN_STATES), terminal="cancelled",
                        cancelled_at=tasks.NOW, values={"last_error": reason})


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
        claim = "summary_claim_" + token_hex(12)
        lease = tasks.acquire_lease(connection, SUMMARY, row["task_id"], claim, lease_seconds,
                                    {"step": "claimed", "claim_id": claim, "holder": holder})
        if lease is None:
            continue
        size += row["evidence_chars"]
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
    if row["progress"]["holder"] != holder:
        raise PermissionError("这个摘要认领属于另一个 Resident")
    return project(row)


def renew_claim(connection, claim, holder, seconds):
    row = held_claim(connection, claim, holder, lock=True)
    renewed = tasks.renew_lease(connection, row, seconds, uncancelled=True, touch=True)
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
    retry = state == "queued"
    return bool(tasks.record(
        connection, job["kind"], job["task_id"],
        match=tasks.Match(attempt=job, states=("running",), unexpired=True, uncancelled=True),
        terminal=None if retry else state, requeue=retry,
        values={"progress": {"step": step_name}, "result_ref": result or {},
                "last_error": error, "next_attempt_at": next_at or tasks.DEADLINE},
        merge={"payload": payload},
        remove={"payload": [("evidence",)]} if state not in ("succeeded", "failed") else None,
    ))
