"""Fold WALL-owned state into shared owners inside the coordinator's transaction."""
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema
from management_common.state import deletions, reads
from management_common.state.registry import install_notifications, trigger_names
from management_common.tasks.store import enqueue
from management_portal.features.wall.declaration import STATE
from management_portal.features.wall.cleanup_tasks import KIND
from management_portal.features.wall.job_tasks import table as task_table


def migrate(conn):
    wall = _database_schema("portal_wall")
    lifecycle = _database_schema("resource_lifecycle")
    with conn.cursor(row_factory=dict_row) as cur:
        def exists(name):
            return cur.execute("SELECT to_regclass(%s) AS rel", (f"{wall}.{name}",)).fetchone()["rel"]

        scopes_by_audit = {}
        if exists("wall_fixture_registrations"):
            bad = cur.execute(f"""SELECT f.wall_id FROM {wall}.wall_fixture_registrations f
                LEFT JOIN {lifecycle}.allocations l ON (l.resource_id,l.scope_id)=(f.wall_id,f.scope_id)
                LEFT JOIN {wall}.wall_projects p ON p.id=f.wall_id
                LEFT JOIN {wall}.wall_unregister_audit a ON a.audit_id=f.unregister_audit_id
                WHERE l.resource_id IS NULL OR
                    (f.unregister_audit_id IS NULL AND p.project_id IS DISTINCT FROM f.project_id) OR
                    (f.unregister_audit_id IS NOT NULL AND
                     (a.wall_id,a.project_id) IS DISTINCT FROM (f.wall_id,f.project_id)) LIMIT 1""").fetchone()
            if bad:
                raise ValueError(f"WALL fixture provenance mismatch: {bad}")
            scopes_by_audit = {r["unregister_audit_id"]: r["scope_id"] for r in cur.execute(
                f"SELECT unregister_audit_id,scope_id FROM {wall}.wall_fixture_registrations "
                "WHERE unregister_audit_id IS NOT NULL")}
            cur.execute(f"DROP TABLE {wall}.wall_fixture_registrations")
        if exists("wall_unregister_audit"):
            for row in cur.execute(f"SELECT * FROM {wall}.wall_unregister_audit").fetchall():
                scope = scopes_by_audit.get(row["audit_id"], "")
                if not scope and row["authority"] == "orphan_shared_admin":
                    legacy = cur.execute(f"SELECT scope_id FROM {lifecycle}.allocations WHERE resource_id=%s",
                                         (row["wall_id"],)).fetchone()
                    scope = legacy["scope_id"] if legacy else ""
                if not deletions.record(conn, "wall", row["wall_id"], project_id=row["project_id"],
                                        parent_id=row["project_id"], deleted_by=row["actor"],
                                        owner_id=scope,
                                        cause=f"{row['authority']}:{row['audit_id']}", deleted_at=row["removed_at"]):
                    raise ValueError("Conflicting WALL unregister identity")
            cur.execute(f"DROP TABLE {wall}.wall_unregister_audit")
        if exists("wall_readers"):
            maps = {}
            for field in ("readers", "reads", "reviews"):
                for row in cur.execute(f"SELECT * FROM {wall}.wall_{field}"):
                    key = (reads.actor_key(row["actor"]), row["project"])
                    data = maps.setdefault(key, {})
                    marks = data.setdefault("reads" if field == "readers" else field, {})
                    if field != "readers":
                        if marks.setdefault(row["block"], row["revision"]) != row["revision"]:
                            raise ValueError("Conflicting case-normalized WALL digest")
            retired = {row["resource_id"] for row in cur.execute(
                f"SELECT resource_id FROM {deletions.table()} WHERE kind='resident' AND resource_id=ANY(%s)",
                (list({actor for actor, _ in maps}),))}
            for (actor, project), data in maps.items():
                if actor in retired:
                    continue
                reads.merge_data(conn, actor, "wall:" + project, data)
                saved = cur.execute(f"SELECT data FROM {_database_schema('portal_ui')}.conversation_states "
                                    "WHERE actor=%s AND conversation_key=%s",
                                    (actor, "wall:" + project)).fetchone()
                if not saved or any(saved["data"].get(k) != v for k, v in data.items()):
                    raise ValueError("Incomplete WALL digest conversion")
            cur.execute(f"DROP TABLE {wall}.wall_reads,{wall}.wall_reviews,{wall}.wall_readers")
        if exists("wall_resident_cleanup"):
            for row in cur.execute(f"SELECT * FROM {wall}.wall_resident_cleanup").fetchall():
                payload = {k: row[k] for k in ("actor", "project", "block", "resident_ids")}
                enqueue(conn, kind=KIND, task_id=row["cleanup_key"], actor=row["actor"],
                        subject=row["project"], payload=payload)
                conn.execute(f"""UPDATE {task_table()} SET next_attempt_at=coalesce(%s,next_attempt_at),
                    attempts=%s,last_error=%s,progress=jsonb_build_object('removed',%s::boolean)
                    WHERE kind=%s AND task_id=%s""", (row["retry_at"], row["attempt"] or 0,
                    row["error"] or "", bool(row["removed"]), KIND, row["cleanup_key"]))
            cur.execute(f"DROP TABLE {wall}.wall_resident_cleanup")
        cur.execute(f"DROP TABLE IF EXISTS {wall}.wall_settings")
        if exists("wall_projects"):
            install_notifications(conn, (STATE,))


def verify(conn):
    wall = _database_schema("portal_wall")
    for suffix in ("reads", "reviews", "readers", "unregister_audit", "fixture_registrations", "settings", "resident_cleanup"):
        name = wall + ".wall_" + suffix
        if conn.execute("SELECT 1 WHERE to_regclass(%s) IS NOT NULL", (name,)).fetchone():
            raise ValueError(f"Retired relation still present: {name}")
    for trigger in trigger_names(STATE.notifications[0]):
        if conn.execute("""SELECT 1 WHERE to_regclass(%s) IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(%s) AND tgname=%s
                AND tgenabled IN ('O','A'))""", (wall+".wall_projects", wall+".wall_projects", trigger)).fetchone():
            raise ValueError(f"Missing WALL schedule notification trigger: {trigger}")
