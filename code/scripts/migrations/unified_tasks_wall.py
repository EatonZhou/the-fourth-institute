"""Offline conversion of WALL job lifecycle after installing the unified task schema."""
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_portal.features.wall import job_tasks


def migrate(connection):
    schema = _database_schema("portal_wall")
    wall = f'"{schema}".wall_jobs'
    tasks = job_tasks.table()
    with connection.transaction():
        if not connection.execute("SELECT to_regclass(%s) AS t", (wall,)).fetchone()["t"]:
            return 0
        connection.execute(f"LOCK TABLE {wall} IN ACCESS EXCLUSIVE MODE")
        columns = {row["column_name"] for row in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='wall_jobs'",
            (schema,))}
        fields = columns & job_tasks.FIELDS
        if not fields:
            return 0
        if "status" not in fields:
            raise ValueError("Partial WALL lifecycle migration")
        count = 0
        for row in connection.execute(f"SELECT * FROM {wall} ORDER BY id"):
            row = dict(row)
            task_id = row["id"]
            progress = job_tasks.progress(row)
            terminal = job_tasks.TERMINAL.get(row["status"])
            created = row.get("created_at") or datetime.fromtimestamp(0, timezone.utc)
            changed = row.get("updated_at") or row.get("completed_at") or created
            ended = (row.get("completed_at") or changed) if terminal else None
            payload = job_tasks.inputs(row)
            old = connection.execute(f"SELECT * FROM {tasks} WHERE kind=%s AND task_id=%s FOR UPDATE",
                                     (job_tasks.KIND, task_id)).fetchone()
            if old and (old["owner_service"] != "Web" or old["order_key"] or old["merge_key"]
                        or old["payload"] not in ({}, payload) or old["actor"] not in ("", row.get("actor"))
                        or old["subject"] not in ("", row.get("project"))):
                raise ValueError(f"Conflicting WALL task identity {task_id}")
            deadline = old["deadline_at"] if old else created + job_tasks.LIFETIME
            # At cutover the former scanner is stopped. Resume the original invocation
            # with its stored request/message receipt, including pending submissions.
            target = {
                "kind": job_tasks.KIND, "task_id": task_id, "owner_service": "Web",
                "actor": row.get("actor") or "", "subject": row.get("project") or "",
                "payload": payload, "progress": progress, "state": terminal or "queued",
                "result_ref": {"wall_job_id": task_id}, "created_at": created, "updated_at": changed,
                "ended_at": ended, "cancel_requested_at": changed if row.get("cancel_requested") else None,
                "last_error": (row.get("error") or (old["last_error"] if old else "")),
                "deadline_at": deadline, "next_attempt_at": old["next_attempt_at"] if old else min(created, deadline),
                "lease_owner": None, "lease_until": None,
            }
            keys = list(target)
            values = [Jsonb(v) if isinstance(v, dict) else v for v in target.values()]
            updates = ",".join(f"{key}=excluded.{key}" for key in keys[2:])
            saved = connection.execute(
                f"INSERT INTO {tasks} ({','.join(keys)}) VALUES ({','.join(['%s'] * len(keys))}) "
                f"ON CONFLICT (kind,task_id) DO UPDATE SET {updates} RETURNING *", values).fetchone()
            if any(saved[k] != v for k, v in target.items()):
                raise ValueError(f"WALL task mapping mismatch {task_id}")
            if not terminal and row.get("cancel_requested"):
                job_tasks.enqueue_stop(connection, row)
            count += 1
        connection.execute(f"ALTER TABLE {wall} " + ",".join(f'DROP COLUMN "{k}"' for k in sorted(fields)))
    return count
