"""Current unified task schema. Initial installation and offline upgrade share these constraints."""

from management_common.portal.database import _database_schema

SERVICES = ("SocietyService", "ResourceService", "ExecutionService", "Web")
ACTIVE = "('queued','running','expiring')"
TERMINAL = "('succeeded','failed','cancelled')"
MERGEABLE = "state='queued' AND attempts=0 AND cancel_requested_at IS NULL AND merge_key IS NOT NULL"


def schema():
    return '"' + _database_schema("business_tasks") + '"'


def install_schema(c):
    s = schema()
    c.execute(f"""CREATE TABLE IF NOT EXISTS {s}.tasks (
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
        owner_service text PRIMARY KEY CHECK (owner_service IN {SERVICES}), owner text, lease_until timestamptz,
        run_cursor text NOT NULL DEFAULT '', expiry_cursor text NOT NULL DEFAULT ''
    )""")
    c.execute(
        f"""INSERT INTO {s}.scanner(owner_service) SELECT unnest(%s::text[])
                  ON CONFLICT DO NOTHING""",
        (list(SERVICES),),
    )
    c.execute(f"""CREATE UNIQUE INDEX IF NOT EXISTS tasks_active_paper_translation
                  ON {s}.tasks(kind,merge_key) WHERE kind='paper-translation' AND ended_at IS NULL""")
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
        c.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {s}.tasks {target}")
    install_due_statistics(c)
    c.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS tasks_queued_merge ON {s}.tasks(kind,merge_key) WHERE {MERGEABLE}"
    )
    c.execute(f"CREATE INDEX IF NOT EXISTS tasks_merged_ids ON {s}.tasks USING gin(merged_inputs) WHERE merged_inputs <> '{{}}'")
    install_cascade_cancellation(c)
    c.execute(f"""CREATE OR REPLACE FUNCTION {s}.notify_task_change() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE identity_hint text;
    BEGIN
        IF TG_OP='UPDATE' AND (OLD.task_id,OLD.actor,OLD.subject)
                IS DISTINCT FROM (NEW.task_id,NEW.actor,NEW.subject) THEN
            -- Previous viewers also need to discard withdrawn or superseded rows.
            PERFORM pg_notify('business_tasks_changed', TG_TABLE_SCHEMA || ':[]');
        ELSIF TG_OP='INSERT' OR (OLD.state,OLD.progress,OLD.result_ref,OLD.cancel_requested_at,OLD.last_error,OLD.deadline_at)
                IS DISTINCT FROM (NEW.state,NEW.progress,NEW.result_ref,NEW.cancel_requested_at,NEW.last_error,NEW.deadline_at) THEN
            identity_hint := json_build_array(NEW.kind, NEW.task_id)::text;
            PERFORM pg_notify('business_tasks_changed', TG_TABLE_SCHEMA || ':' ||
                CASE WHEN octet_length(identity_hint) < 7800 THEN identity_hint ELSE '[]' END);
        END IF;
        IF TG_OP='INSERT' OR NEW.state IS DISTINCT FROM OLD.state OR NEW.task_id IS DISTINCT FROM OLD.task_id
           OR NEW.deadline_at IS DISTINCT FROM OLD.deadline_at
           OR NEW.cancel_requested_at IS DISTINCT FROM OLD.cancel_requested_at
           OR NEW.next_attempt_at IS DISTINCT FROM OLD.next_attempt_at THEN
            PERFORM pg_notify('business_tasks_wake', TG_TABLE_SCHEMA || ':' || NEW.owner_service);
        END IF;
        RETURN NULL;
    END $$""")
    c.execute(f"""CREATE OR REPLACE TRIGGER task_created AFTER INSERT ON {s}.tasks
                  FOR EACH ROW EXECUTE FUNCTION {s}.notify_task_change()""")
    c.execute(f"""CREATE OR REPLACE TRIGGER task_changed AFTER UPDATE ON {s}.tasks FOR EACH ROW
        WHEN ((OLD.state,OLD.task_id,OLD.progress,OLD.result_ref,OLD.cancel_requested_at,OLD.next_attempt_at,OLD.last_error,OLD.deadline_at,OLD.subject,OLD.actor)
         IS DISTINCT FROM (NEW.state,NEW.task_id,NEW.progress,NEW.result_ref,NEW.cancel_requested_at,NEW.next_attempt_at,NEW.last_error,NEW.deadline_at,NEW.subject,NEW.actor))
        EXECUTE FUNCTION {s}.notify_task_change()""")


def install_due_statistics(connection):
    # PG cannot reliably estimate the time range using expression statistics
    # from a partial index. A bad estimate makes the idle scanner read all rows.
    s = schema()
    connection.execute(f"CREATE STATISTICS IF NOT EXISTS {s}.tasks_attempt_due_stats "
                       f"ON (coalesce(lease_until,next_attempt_at)) FROM {s}.tasks")


def constraint_rules():
    return {
        "tasks_owner": f"owner_service IN {SERVICES}",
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
        RETURNS void LANGUAGE sql AS $$ UPDATE {s}.tasks SET state='cancelled',lease_owner=NULL,
        lease_until=NULL,ended_at=now(),updated_at=now() WHERE kind=task_kind AND task_id=identity
        AND state IN {ACTIVE} $$""")
