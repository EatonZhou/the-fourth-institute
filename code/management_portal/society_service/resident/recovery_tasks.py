"""The per-input recovery task owns retry policy, attempts and account history."""
from .. import background_tasks as tasks
from ..state_store import get_lineage_data_store


def entries(record, message_id=None):
    rid = record["resident_id"]
    with get_lineage_data_store().database.read() as c:
        rows = c.execute(f"""SELECT DISTINCT ON (payload->'key'->>1) payload,progress
            FROM {tasks.table()} WHERE kind=%s AND subject=%s AND (%s::text IS NULL OR payload->'key'->>1=%s)
            ORDER BY payload->'key'->>1,created_at DESC,task_id DESC""", (tasks.RECOVERY, rid, message_id, message_id)).fetchall()
    return {row["payload"]["key"][1]: dict(row["progress"]) for row in rows}


def ensure(c, rid, mid):
    key = [rid, mid]
    task = tasks.current(c, tasks.RECOVERY, key, writing=True)
    if task:
        return task["task_id"]
    prior = c.execute(f"""SELECT progress FROM {tasks.table()} WHERE kind=%s AND subject=%s
        AND payload->'key'->>1=%s ORDER BY created_at DESC,task_id DESC LIMIT 1""",
                      (tasks.RECOVERY, rid, mid)).fetchone()
    task_id = tasks.admit(c, tasks.RECOVERY, key, {})
    if prior and prior["progress"]:
        tasks.store.record(c, tasks.RECOVERY, task_id, merge={"progress": prior["progress"]})
    return task_id


def update(record, mid, values, *, remove=()):
    with get_lineage_data_store().database.transaction() as c:
        task_id = ensure(c, record["resident_id"], mid)
        tasks.store.record(c, tasks.RECOVERY, task_id, merge={"progress": values},
                           remove={"progress": [[key] for key in remove]} if remove else None)
