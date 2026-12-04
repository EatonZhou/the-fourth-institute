"""Offline migration of workbench generation receipts, inside the caller's transaction."""
from datetime import datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema
from management_portal.workbench.generation_storage import GENERATION, TERMINALS


def migrate(connection):
    from management_common.tasks.store import enqueue

    workbenches = _database_schema("workbenches")
    tasks = f'"{_database_schema("business_tasks")}".tasks'
    generations = f'"{workbenches}".generations'
    legacy = ("actor", "status", "error", "created_at", "input_state", "input_updated_at",
              "input_error_json", "resident_state_json")
    with connection.transaction():
        if not connection.execute("SELECT to_regclass(%s) AS relation", (generations,)).fetchone()["relation"]:
            return 0
        connection.execute(f"LOCK TABLE {generations} IN ACCESS EXCLUSIVE MODE")
        columns = {row["attname"] for row in connection.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND NOT attisdropped",
            (generations,))}
        if columns.isdisjoint(legacy):
            return 0
        if not set(legacy) <= columns:
            raise ValueError("Incomplete legacy workbench generation schema")
        count = 0
        for row in connection.execute(f"""SELECT g.*, a.id IS NULL AS orphan FROM {generations} g
                       LEFT JOIN "{workbenches}".apps a ON a.id=g.workbench_id"""):
            phase = row["status"]
            if phase not in (*TERMINALS, "running", "submitting"):
                raise ValueError(f"Unknown generation status for {row['id']}: {phase}")
            actor, subject = row["actor"], row["workbench_id"] or ""
            created = row["created_at"] or datetime.fromtimestamp(0, timezone.utc)
            updated = max(created, row["input_updated_at"] or created, row["applied_at"] or created)
            error = row["error"] or ""
            if phase in ("submitting", "running") and subject and row["orphan"]:
                phase, error = "cancelled", "所属工作台已删除"
            terminal = TERMINALS.get(phase)
            step = {"submitting": "submission", "running": "awaiting_reply", "conflict": "conflict"}.get(phase)
            progress = {"step": step} if step else {}
            if row["input_error_json"] is not None:
                progress["input_error"] = row["input_error_json"]
            prior = connection.execute(f"""SELECT actor,subject,payload,last_error FROM {tasks}
                          WHERE kind=%s AND task_id=%s FOR UPDATE""", (GENERATION, row["id"])).fetchone()
            if prior and (prior["actor"] not in ("", actor) or prior["subject"] not in ("", subject)
                          or prior["payload"] != {}):
                raise ValueError(f"Existing task identity conflicts with generation {row['id']}")
            if prior and not error:
                error = prior["last_error"] or ""
            if not prior:
                enqueue(connection, kind=GENERATION, task_id=row["id"], subject=subject, actor=actor,
                        payload={}, deadline_at=created + timedelta(days=1))
            # The old queue acknowledged a failed/conflicting observation as successful.
            # The receipt supplies the historical outcome. Resume unfinished observations by ID.
            connection.execute(f"""UPDATE {tasks} SET actor=%s, subject=%s, state=%s, progress=%s,
                result_ref=jsonb_build_object('generation_id',task_id), created_at=%s, updated_at=%s,
                ended_at=%s, lease_owner=NULL, lease_until=NULL, last_error=%s
                WHERE kind=%s AND task_id=%s""",
                (actor, subject, terminal or "queued", Jsonb(progress), created, updated,
                 updated if terminal else None, error, GENERATION, row["id"]))
            count += 1
        missing = connection.execute(f"""SELECT g.id FROM {generations} g LEFT JOIN {tasks} t
            ON t.task_id=g.id AND t.kind=%s WHERE t.task_id IS NULL OR t.actor<>g.actor
            OR t.subject<>coalesce(g.workbench_id,'') OR t.result_ref->>'generation_id' IS DISTINCT FROM g.id
            LIMIT 1""", (GENERATION,)).fetchone()
        if missing:
            raise ValueError(f"Unmapped workbench generation: {missing['id']}")
        connection.execute(f"ALTER TABLE {generations} " + ", ".join("DROP COLUMN " + col for col in legacy))
        return count
