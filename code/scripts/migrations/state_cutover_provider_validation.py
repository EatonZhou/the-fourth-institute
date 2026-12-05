"""Move armed provider timers to the Society scanner while preserving their deadline and stage."""
from management_common.provider.validation_timeouts import TASK_KIND


def migrate(conn):
    if conn.execute("SELECT to_regclass('provider_validation.pending_checks')").fetchone()[0] is None:
        return
    conn.execute("""
        INSERT INTO business_tasks.tasks(kind, task_id, owner_service, subject, payload, progress,
                created_at, updated_at, next_attempt_at, deadline_at)
        SELECT %s, attempt_id::text, 'SocietyService', provider,
               jsonb_build_object('provider',provider,'candidate',candidate,'limit_seconds',limit_seconds),
               jsonb_build_object('stage',stage), due_at-limit_seconds*interval '1 second',
               transaction_timestamp(), due_at, due_at FROM provider_validation.pending_checks
    """, (TASK_KIND,))
    if conn.execute("""
        SELECT 1 FROM provider_validation.pending_checks p
        LEFT JOIN business_tasks.tasks t ON t.kind=%s AND t.task_id=p.attempt_id::text
        WHERE t.task_id IS NULL OR t.deadline_at<>p.due_at OR t.next_attempt_at<>p.due_at
            OR t.progress->>'stage' IS DISTINCT FROM p.stage LIMIT 1
    """, (TASK_KIND,)).fetchone():
        raise ValueError("Provider validation timer lost its deadline or current stage")
    conn.execute("DROP TABLE provider_validation.pending_checks RESTRICT")


def verify(conn):
    if conn.execute("SELECT to_regclass('provider_validation.pending_checks')").fetchone()[0] is not None:
        raise ValueError("The previous provider timer queue still exists")
    conn.execute("SELECT sequence,provider,candidate,stage,limit_seconds,expired_at FROM provider_validation.timeouts LIMIT 0")
