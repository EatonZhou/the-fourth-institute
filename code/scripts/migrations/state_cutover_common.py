"""Install shared state after the domain DDL in the caller's transaction."""
from management_common.tasks.schema import ACTIVE, install_due_statistics, schema
from management_common.state.registry import declarations, install_notifications, physical_name, trigger_names


def _index_ready(conn):
    s = schema()
    result = conn.execute("""
        SELECT i.indisvalid AND i.indisready AND i.indrelid = to_regclass(%s)
          AND pg_get_indexdef(i.indexrelid, 1, true) = 'owner_service'
          AND lower(pg_get_indexdef(i.indexrelid, 2, true)) = 'coalesce(lease_until, next_attempt_at)'
          AND pg_get_indexdef(i.indexrelid, 3, true) = 'kind'
          AND pg_get_indexdef(i.indexrelid, 4, true) = 'task_id'
        AS ready FROM pg_index i WHERE i.indexrelid=to_regclass(%s)
        """, (s + ".tasks", s + ".tasks_owner_due")).fetchone()
    return result and (result["ready"] if isinstance(result, dict) else result[0])


def _entries():
    import management_portal  # assemble installed feature contributions for offline migrations
    return declarations()


def migrate(conn):
    s = schema()
    if not _index_ready(conn):
        conn.execute(f"DROP INDEX IF EXISTS {s}.tasks_owner_due")
        conn.execute(f"CREATE INDEX tasks_owner_due ON {s}.tasks "
                     f"(owner_service,coalesce(lease_until,next_attempt_at),kind,task_id) WHERE state IN {ACTIVE}")
    install_due_statistics(conn)
    conn.execute(f"ANALYZE {s}.tasks")
    install_notifications(conn, _entries())


def verify(conn):
    if not _index_ready(conn):
        raise ValueError("The owner/due time task index is unavailable")
    for entry in _entries():
        for rule in entry.notifications:
            table = physical_name(rule.table)
            for trigger in trigger_names(rule):
                if not conn.execute("""SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(%s)
                                      AND tgname=%s AND tgenabled IN ('O','A')""",
                                    (table, trigger)).fetchone():
                    raise ValueError(f"Missing enabled notification trigger {table}.{trigger}")
