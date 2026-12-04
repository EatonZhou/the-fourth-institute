"""Transactional upgrade of the shared task owner; the caller supplies an offline dict_row connection."""

from psycopg import sql

from management_common.portal.database import _database_schema
from management_common.runtime_configuration import configuration
from management_common.tasks.kinds import declaration
from management_common.tasks.schema import (
    SERVICES,
    constraint_rules,
    install_schema,
    schema,
)
from management_common.tasks.store import routing_key


def _columns(c, relation):
    return {
        r["attname"]
        for r in c.execute(
            "SELECT attname FROM pg_attribute WHERE attrelid=to_regclass(%s) AND attnum>0 AND NOT attisdropped",
            (relation,),
        ).fetchall()
    }


def _restore_principals(c, tasks):
    # Old task IDs are admission IDs. Only the matching durable admission or frozen
    # payload can establish the original subject and initiator after an object is deleted.
    lookups = (
        ("resource-registration", configuration().resource_schema, "resource_registration_operations", "operation_id", "r.resource_id", "r.actor"),
        ("resource-creation", "directory_lifecycle", "resource_creations", "operation_id", "r.resource_id", "r.actor"),
        ("resource-fork-creation", "directory_lifecycle", "society_creation_intents", "operation_id",
         "r.snapshot->>'resident_id'", "r.request->>'actor'"),
        ("resource-lineage-creation", "directory_lifecycle", "society_creation_intents", "operation_id",
         "r.snapshot->>'lineage_id'", "NULL::text"),
        ("execution.failed_session_binding", "execution_runtime", "executions", "execution_id", "r.execution_id", "r.actor"),
    )
    for kind, owner, relation, key, subject, actor in lookups:
        source = sql.Identifier(_database_schema(owner), relation).as_string(c)
        if c.execute("SELECT to_regclass(%s) AS source", (source,)).fetchone()["source"]:
            c.execute(f"""UPDATE {tasks} t SET subject=coalesce({subject},''),actor=coalesce({actor},'')
                FROM {source} r WHERE t.kind=%s AND t.task_id=r.{key}""", (kind,))
    for kind, field in (("chatroom.delivery", "chatroom_id"), ("execution.after_login", "account_id"),
                        ("workbench.projection_release", "resource_id"), ("home_report.media", "report_id")):
        c.execute(f"UPDATE {tasks} SET subject=payload->>%s WHERE kind=%s AND payload->>%s IS NOT NULL",
                  (field, kind, field))
    deliveries = sql.Identifier(_database_schema("chatrooms"), "deliveries").as_string(c)
    if c.execute("SELECT to_regclass(%s) AS source", (deliveries,)).fetchone()["source"]:
        c.execute(f"""UPDATE {tasks} t SET actor=d.delivery_json->>'delivered_by' FROM {deliveries} d
            WHERE t.kind='chatroom.delivery' AND t.task_id=d.id AND t.subject=d.chatroom_id
              AND d.delivery_json->>'delivered_by' IS NOT NULL""")
    c.execute(f"""UPDATE {tasks} SET subject=split_part(payload->>'address','/file/',1)
        WHERE kind='home_report.explanation_media' AND strpos(payload->>'address','/file/')>1""")


def _upgrade_tasks(c, s):
    t = s + ".tasks"
    c.execute(f"LOCK TABLE {t} IN ACCESS EXCLUSIVE MODE")
    counts = c.execute(f"SELECT kind,count(*) AS count FROM {t} GROUP BY kind ORDER BY kind").fetchall()
    policies = {r["kind"]: declaration(r["kind"]) for r in counts}
    # Keep unrelated constraints and refuse unfamiliar old state contracts.
    checks = c.execute(
        """SELECT conname FROM pg_constraint
        WHERE conrelid=to_regclass(%s) AND contype='c' AND (
            SELECT attnum FROM pg_attribute WHERE attrelid=conrelid AND attname='state')=ANY(conkey)""",
        (t,),
    ).fetchall()
    known = {"tasks_state_check", "tasks_check1", "tasks_check2"}
    if {r["conname"] for r in checks} != known:
        raise RuntimeError("Unexpected legacy task state constraints; review before upgrade")
    for r in checks:
        c.execute(
            sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(sql.SQL(t), sql.Identifier(r["conname"]))
        )
    c.execute(f"""ALTER TABLE {t}
        ADD COLUMN owner_service text, ADD COLUMN merged_inputs jsonb NOT NULL DEFAULT '{{}}',
        ADD COLUMN subject text NOT NULL DEFAULT '', ADD COLUMN actor text NOT NULL DEFAULT '',
        ADD COLUMN order_key text, ADD COLUMN merge_key text,
        ADD COLUMN progress jsonb NOT NULL DEFAULT '{{}}', ADD COLUMN cancel_requested_at timestamptz,
        ADD COLUMN result_ref jsonb NOT NULL DEFAULT '{{}}',
        ADD COLUMN created_at timestamptz, ADD COLUMN updated_at timestamptz, ADD COLUMN ended_at timestamptz,
        ALTER COLUMN next_attempt_at SET DEFAULT clock_timestamp()""")
    for kind, policy in policies.items():
        # next_attempt_at is the old writer's last scheduling/acknowledgement timestamp,
        # not an independently measured creation time. Domain migrations restore their original times.
        c.execute(
            f"""UPDATE {t} SET owner_service=%s,
            state=CASE WHEN state='expiring' AND lease_owner IS NULL THEN 'queued' ELSE state END,
            created_at=least(next_attempt_at,deadline_at),
            updated_at=next_attempt_at,
            ended_at=CASE WHEN state IN ('succeeded','failed') THEN next_attempt_at END
            WHERE kind=%s""",
            (policy.owner_service, kind),
        )
    c.execute(f"""ALTER TABLE {t} ALTER COLUMN owner_service SET NOT NULL,
        ALTER COLUMN created_at SET NOT NULL, ALTER COLUMN created_at SET DEFAULT clock_timestamp(),
        ALTER COLUMN updated_at SET NOT NULL, ALTER COLUMN updated_at SET DEFAULT clock_timestamp()""")
    for name, rule in constraint_rules().items():
        c.execute(f"ALTER TABLE {t} ADD CONSTRAINT {name} CHECK ({rule})")
    # Business owners enrich ID-only legacy payloads from their own original tables.
    deferred = {}
    for kind, policy in policies.items():
        if not (policy.order_by or policy.merge_by):
            continue
        for row in c.execute(f"SELECT task_id,payload,subject FROM {t} WHERE kind=%s", (kind,)).fetchall():
            try:
                order = routing_key(policy.order_by, row["payload"], row["subject"])
                merge = routing_key(policy.merge_by, row["payload"], row["subject"])
            except ValueError:
                deferred[kind] = deferred.get(kind, 0) + 1
                continue
            c.execute(
                f"UPDATE {t} SET order_key=%s,merge_key=%s WHERE kind=%s AND task_id=%s",
                (order, merge, kind, row["task_id"]),
            )
    _restore_principals(c, t)
    # The owner-filtered partial indexes replace both unscoped queue indexes.
    for index in ("tasks_due", "tasks_deadline"):
        c.execute(f"DROP INDEX IF EXISTS {s}.{index}")
    return {"mapped": {r["kind"]: r["count"] for r in counts}, "routing_requires_domain_backfill": deferred}


def migrate(connection):
    """Reuse the caller's transaction. Errors roll back all schema/data changes together."""
    s = schema()
    result = {"mapped": {}, "routing_requires_domain_backfill": {}}
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (s + ":unified-tasks",))
        connection.execute(f"CREATE SCHEMA IF NOT EXISTS {s}")
        cols = _columns(connection, s + ".tasks")
        if cols and "owner_service" not in cols:
            result = _upgrade_tasks(connection, s)
        if "singleton" in _columns(connection, s + ".scanner"):
            # The singleton belonged exclusively to the Web scanner. Preserve its
            # original holder/deadline; leases on individual jobs also stay intact.
            connection.execute(f"""ALTER TABLE {s}.scanner ADD COLUMN owner_service text NOT NULL DEFAULT 'Web',
                ADD COLUMN run_cursor text NOT NULL DEFAULT '', ADD COLUMN expiry_cursor text NOT NULL DEFAULT ''""")
            connection.execute(f"""ALTER TABLE {s}.scanner DROP COLUMN singleton,
                ALTER COLUMN owner_service DROP DEFAULT, ADD PRIMARY KEY(owner_service),
                ADD CHECK(owner_service IN {SERVICES})""")
        install_schema(connection)
    return result


def verify(connection):
    """Run after all domain mappings; surface active tasks that cannot follow their declared routing policy."""
    s = schema()
    issues = []
    for row in connection.execute(f"SELECT DISTINCT kind,owner_service FROM {s}.tasks").fetchall():
        policy = declaration(row["kind"])
        if policy.owner_service != row["owner_service"]:
            issues.append(dict(row))
        if policy.order_by or policy.merge_by:
            active = connection.execute(
                f"""SELECT task_id,subject,payload,order_key,merge_key FROM {s}.tasks
                WHERE kind=%s AND state IN ('queued','running','expiring')""",
                (row["kind"],),
            )
            for task in active:
                try:
                    expected = (
                        routing_key(policy.order_by, task["payload"], task["subject"]),
                        routing_key(policy.merge_by, task["payload"], task["subject"]),
                    )
                except ValueError:
                    issues.append(
                        {"kind": row["kind"], "task_id": task["task_id"], "reason": "missing_routing"}
                    )
                    continue
                if (task["order_key"], task["merge_key"]) != expected:
                    issues.append(
                        {"kind": row["kind"], "task_id": task["task_id"], "reason": "routing_mismatch"}
                    )
    if issues:
        raise ValueError(f"Unresolved task owner or routing: {issues}")
    return {"verified": True}
