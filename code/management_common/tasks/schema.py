"""Current unified task schema. Initial installation and offline upgrade share these constraints."""
from psycopg import sql

from management_common.portal.database import _database_schema

from management_common.state.registry import Notification, StateDeclaration, Table

from .kinds import SERVICES, policies

TASK_RELATION = "business_tasks.tasks"
TASK_CHANGES = Notification(
    TASK_RELATION, "task", ("kind", "task_id"),
    ("state", "progress", "result_ref", "cancel_requested_at", "last_error", "deadline_at"),
    reset_columns=("kind", "task_id", "subject", "actor"),
)
SCANNER_WAKE = Notification(
    TASK_RELATION, "task_wake", "owner_service",
    ("state", "task_id", "deadline_at", "cancel_requested_at", "next_attempt_at"),
)
STATE = StateDeclaration("business_tasks", tables=(
    Table(TASK_RELATION, "history", "clear"),
    Table("business_tasks.scanner", "runtime", "clear"),
), notifications=(TASK_CHANGES, SCANNER_WAKE))

OPEN_STATES = ("queued", "running", "expiring")
ACTIVE = str(OPEN_STATES)
TERMINAL = "('succeeded','failed','cancelled')"
MERGEABLE = "state='queued' AND attempts=0 AND cancel_requested_at IS NULL AND merge_key IS NOT NULL"


def schema_name():
    return _database_schema(STATE.owner)


def schema():
    return '"' + schema_name() + '"'


def wake_scanner(connection, owner_service):
    if owner_service not in SERVICES:
        raise ValueError(f"Unknown scanner owner {owner_service}")
    connection.execute(f"SELECT {schema()}.state_notify(%s,%s,%s)",
                       (schema_name(), SCANNER_WAKE.domain, owner_service))


def task_table():
    return schema() + ".tasks"


def install_schema(c):
    s = schema()
    c.execute(f"""CREATE TABLE IF NOT EXISTS {task_table()} (
        kind text NOT NULL, task_id text NOT NULL, owner_service text NOT NULL,
        subject text NOT NULL DEFAULT '', actor text NOT NULL DEFAULT '',
        order_key text, merge_key text, merged_inputs jsonb NOT NULL DEFAULT '{{}}',
        state text NOT NULL DEFAULT 'queued',
        progress jsonb NOT NULL DEFAULT '{{}}', cancel_requested_at timestamptz,
        payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
        result_ref jsonb NOT NULL DEFAULT '{{}}', deadline_at timestamptz NOT NULL,
        next_attempt_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        lease_owner text, lease_until timestamptz, attempts bigint NOT NULL DEFAULT 0,
        last_error text NOT NULL DEFAULT '', created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp(), ended_at timestamptz,
        PRIMARY KEY(kind,task_id), {constraints()}
    )""")
    c.execute(f"""CREATE TABLE IF NOT EXISTS {s}.scanner (
        owner_service text PRIMARY KEY CHECK (owner_service IN {tuple(SERVICES)}), owner text, lease_until timestamptz,
        run_cursor text NOT NULL DEFAULT '', expiry_cursor text NOT NULL DEFAULT ''
    )""")
    c.execute(
        f"""INSERT INTO {s}.scanner(owner_service) SELECT unnest(%s::text[])
                  ON CONFLICT DO NOTHING""",
        (list(SERVICES),),
    )
    for kind, policy in policies().items():
        if policy.active_merge_index:
            c.execute(sql.SQL("CREATE UNIQUE INDEX IF NOT EXISTS {} ON {}(kind,merge_key) "
                              "WHERE kind={} AND ended_at IS NULL").format(
                sql.Identifier(policy.active_merge_index), sql.SQL(task_table()), sql.Literal(kind)
            ).as_string())
    for name, target in (
        (
            "tasks_owner_due",
            f"(owner_service,coalesce(lease_until,next_attempt_at),kind,task_id) WHERE state IN {ACTIVE}",
        ),
        ("tasks_owner_deadline", f"(owner_service,deadline_at,kind,task_id) WHERE state IN {ACTIVE}"),
        ("tasks_owner_cancel", f"(owner_service,cancel_requested_at,kind,task_id) WHERE state IN {ACTIVE} AND cancel_requested_at IS NOT NULL"),
        ("tasks_owner_active", f"(owner_service,state,kind) WHERE state IN {ACTIVE}"),
        ("tasks_subject_history", "(subject,created_at DESC,kind,task_id)"),
        ("tasks_actor_history", "(actor,created_at DESC,kind,task_id)"),
        ("tasks_kind_history", "(kind,created_at DESC,task_id)"),
        (
            "tasks_ordered",
            f"(owner_service,order_key,created_at,kind,task_id) WHERE order_key IS NOT NULL AND state IN {ACTIVE}",
        ),
    ):
        c.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {task_table()} {target}")
    install_due_statistics(c)
    c.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS tasks_queued_merge ON {task_table()}(kind,merge_key) WHERE {MERGEABLE}"
    )
    c.execute(f"CREATE INDEX IF NOT EXISTS tasks_merged_ids ON {task_table()} USING gin(merged_inputs) WHERE merged_inputs <> '{{}}'")
    install_cascade_cancellation(c)
    install_notifications(c)


def install_notifications(connection):
    from management_common.state.registry import install_notifications as install
    install(connection, (STATE,))


def install_due_statistics(connection):
    # PG cannot reliably estimate the time range using expression statistics
    # from a partial index. A bad estimate makes the idle scanner read all rows.
    s = schema()
    connection.execute(f"CREATE STATISTICS IF NOT EXISTS {s}.tasks_attempt_due_stats "
                       f"ON (coalesce(lease_until,next_attempt_at)) FROM {task_table()}")


def constraint_rules():
    return {
        "tasks_owner": f"owner_service IN {tuple(SERVICES)}",
        "tasks_state": f"state IN {ACTIVE} OR state IN {TERMINAL}",
        "tasks_attempt_lease": "(lease_owner IS NULL)=(lease_until IS NULL) AND "
        "(state IN ('running','expiring'))=(lease_owner IS NOT NULL)",
        "tasks_ended": f"(state IN {TERMINAL})=(ended_at IS NOT NULL)",
        "tasks_objects": "jsonb_typeof(progress)='object' AND jsonb_typeof(result_ref)='object'",
        "tasks_attempt_count": "attempts>=0",
    }


def constraints():
    return ", ".join(f"CONSTRAINT {name} CHECK ({rule})" for name, rule in constraint_rules().items())


def install_cascade_cancellation(c):
    s = schema()
    # FK cascades run inside PostgreSQL. Their owner triggers use this task
    # store entry point to settle selected rows in the same transaction.
    c.execute(f"""CREATE OR REPLACE FUNCTION {s}.cancel_active_task(task_kind text, identity text)
        RETURNS void LANGUAGE sql AS $$ UPDATE {task_table()} SET state='cancelled',lease_owner=NULL,
        lease_until=NULL,ended_at=now(),updated_at=now() WHERE kind=task_kind AND task_id=identity
        AND state IN {ACTIVE} $$""")
