"""Drive one queued Society projection synchronously in an isolated test."""
from management_common.tasks import store
from management_portal.society_service.family.resource_projection import KIND, publish


def reconcile_projection():
    database = store.database()
    with database.transaction() as connection:
        row = connection.execute(f"""SELECT task_id FROM {store.schema()}.tasks WHERE kind=%s
            AND state='queued' AND next_attempt_at <= clock_timestamp()
            ORDER BY created_at,task_id LIMIT 1""", (KIND,)).fetchone()
        if not row:
            return 0
        job = store.claim_one(connection, "projection-test", KIND, row["task_id"],
                              owner_service="SocietyService", lease_seconds=60)
    if not job:
        return 0
    try:
        publish(job["task_id"], job["payload"])
    except Exception as exc:
        with database.transaction() as connection:
            store.finish(connection, job, delay=1, error=type(exc).__name__)
        raise
    with database.transaction() as connection:
        assert store.finish(connection, job)
    return 1
