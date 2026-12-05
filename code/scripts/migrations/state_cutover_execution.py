"""Atomic execution-owner migration. Call migrate and verify in the cutover transaction."""
from psycopg.rows import dict_row, tuple_row

from management_common.state.registry import install_notifications, trigger_names
from management_portal.execution.accounts.observation_store import SAMPLE_VALUE_SQL
from management_portal.execution.agent_data import current_execution
from management_portal.execution.agent_data.data_tables import NATIVE_LINK_INDEX
from management_portal.execution.scheduler.changes import install_change_triggers
from management_portal.execution.state import EXECUTION_STATE


HARNESSES = {
    "harness_evolution": ("harness_strategy_observations", "harness_quality_labels",
                          "harness_turn_calls", "harness_policy_events", "harness_policy_cells", "maintenance_runs"),
    "harness_effectiveness": ("harness_strategy_observations", "harness_quality_labels"),
    "harness_auto_policy": ("harness_auto_policy_state",),
    "harness_evolution_backup": ("legacy_harness_strategy_observations", "legacy_harness_quality_labels",
                                 "legacy_harness_auto_policy_state"),
}


def require_clear(c, query, reason):
    if c.execute(query).fetchone():
        raise ValueError(reason)


def harness(c):
    c.execute("DROP VIEW agent.harness_execution_facts, agent.harness_compaction_events, execution_runtime.harness_call_facts, "
              "harness_evolution.harness_observations, harness_effectiveness.harness_observations")
    for table, mirror in (("harness_auto_policy_state", "harness_auto_policy"),
                          ("harness_strategy_observations", "harness_effectiveness"),
                          ("harness_quality_labels", "harness_effectiveness")):
        for owner in (mirror, "harness_evolution"):
            for op, ending in (("lock", "statement"), ("sync", "row")):
                c.execute(f"DROP TRIGGER f5_{op}_{table}_{ending} ON {owner}.{table}")
        for op in ("lock", "sync"):
            c.execute(f"DROP FUNCTION harness_evolution.f5_{op}_{table}()")
    c.execute("ALTER TABLE harness_evolution.harness_auto_policy_state SET SCHEMA execution_runtime")
    for schema, tables in HARNESSES.items():
        for table in tables:
            c.execute(f"DROP TABLE {schema}.{table}")
        c.execute(f"DROP SCHEMA {schema}")


def agent(c):
    c.execute("SET LOCAL search_path TO agent")
    c.execute("DROP TRIGGER observe_execution ON executions")
    for name in ("insert", "delete", "edit"):
        c.execute(f"DROP TRIGGER observe_primary_input_{name} ON execution_inputs")
    with c.connection.cursor(row_factory=dict_row) as owner_cursor:
        current_execution.install(owner_cursor)
    fields = [name for name, _ in current_execution.COLUMNS]
    predicate = "o.agent_id ~ '^resident_[0-9a-f]{12}$'"
    c.execute("UPDATE agents a SET " + ", ".join(f"current_{name}=o.{name}" for name in fields)
              + " FROM current_execution_observations o WHERE o.agent_id=a.agent_id AND " + predicate)
    require_clear(c, "SELECT 1 FROM current_execution_observations o LEFT JOIN agents a USING(agent_id) WHERE "
                  + predicate + " AND (" + " OR ".join(f"o.{f} IS DISTINCT FROM a.current_{f}" for f in fields)
                  + ") LIMIT 1", "Unmapped Resident execution observation")
    c.execute("DROP TABLE current_execution_observations, tool_prompt_revision, agent_store_meta")
    c.execute("ALTER TABLE tool_prompt_receipts DROP COLUMN revision")
    c.execute("""ALTER TABLE executions ADD COLUMN subscription_native_link jsonb
                 CHECK (jsonb_typeof(subscription_native_link) = 'object')""")
    require_clear(c, """SELECT 1 FROM agent_operations o WHERE kind='subscription_native_link'
                  AND NOT EXISTS (SELECT FROM executions e WHERE e.execution_id=o.data_json->>'execution_id')
                  LIMIT 1""", "Native link has no execution owner")
    c.execute("""WITH grouped AS (
                   SELECT data_json->>'execution_id' AS execution_id,
                          jsonb_object_agg(operation_id, jsonb_build_object(
                              'agent_id',agent_id, 'session_ref',session_ref,
                              'created_at',created_at, 'data',data_json)) AS receipts
                   FROM agent_operations WHERE kind='subscription_native_link'
                   GROUP BY data_json->>'execution_id'
                 )
                 UPDATE executions e SET subscription_native_link=g.receipts
                 FROM grouped g WHERE e.execution_id=g.execution_id""")
    # Reconstruct the complete old records (including opaque IDs) before removing the originals.
    require_clear(c, """WITH old_links AS (
                    SELECT data_json->>'execution_id' execution_id, operation_id, agent_id, session_ref,
                           created_at, data_json FROM agent_operations WHERE kind='subscription_native_link'
                 ), new_links AS (
                    SELECT e.execution_id, r.key operation_id, r.value->>'agent_id' agent_id,
                           r.value->>'session_ref' session_ref, (r.value->>'created_at')::timestamptz created_at,
                           r.value->'data' data_json
                    FROM executions e CROSS JOIN LATERAL jsonb_each(e.subscription_native_link) r
                    WHERE e.subscription_native_link IS NOT NULL
                 )
                 SELECT 1 FROM old_links o FULL JOIN new_links n USING(execution_id,operation_id)
                 WHERE o.operation_id IS NULL OR n.operation_id IS NULL OR
                   (o.agent_id,o.session_ref,o.created_at,o.data_json)
                   IS DISTINCT FROM (n.agent_id,n.session_ref,n.created_at,n.data_json) LIMIT 1""",
                  "Native link membership or content changed")
    c.execute(NATIVE_LINK_INDEX)
    require_clear(c, """SELECT 1 FROM operation_positions p JOIN agent_operations o ON p.event_ref=o.operation_id
             WHERE o.kind IN ('operation_relation','subscription_native_link') LIMIT 1""", "Permanent trace references an operation")
    c.execute("DELETE FROM agent_operations WHERE kind IN ('operation_relation','subscription_native_link')")


def accounts(c):
    require_clear(c, """SELECT 1 FROM execution_account_usage.accounts a WHERE a.observed_at IS DISTINCT FROM
        (SELECT max(d.observed_at) FROM execution_account_usage.daily_usage d
          WHERE (d.account_id,d.provider)=(a.account_id,a.provider)) LIMIT 1""", "Account usage time cannot be derived")
    for name in ("accounts", "daily_usage"):
        c.execute(f"ALTER TABLE execution_accounts.{name} DETACH PARTITION execution_account_usage.{name}")
        require_clear(c, f"SELECT 1 FROM pg_inherits WHERE inhparent='execution_accounts.{name}'::regclass",
                      "Unexpected account usage partition")
        c.execute(f"DROP TABLE execution_accounts.{name}")
    c.execute("DROP TABLE execution_account_usage.accounts, execution_accounts.account_usage_partition_state")
    c.execute("ALTER TABLE execution_account_usage.daily_usage DROP COLUMN service")
    require_clear(c, "SELECT 1 FROM execution_accounts.backend_roles LIMIT 1", "A Backend role was created after planning")
    c.execute("DROP TABLE execution_accounts.backend_roles")
    c.execute("SET LOCAL search_path TO execution_accounts")
    c.execute("""ALTER TABLE login_states ALTER COLUMN state DROP NOT NULL, ALTER COLUMN observed_at DROP NOT NULL,
        ADD COLUMN session_state text, ADD COLUMN verification_code text NOT NULL DEFAULT '',
        ADD COLUMN verification_url text NOT NULL DEFAULT '', ADD COLUMN error text NOT NULL DEFAULT '',
        ADD COLUMN started_at timestamptz, ADD COLUMN expires_at timestamptz, ADD COLUMN updated_at timestamptz,
        ADD COLUMN hook_state text NOT NULL DEFAULT ''""")
    fields = "verification_code,verification_url,error,started_at,expires_at,updated_at,hook_state"
    c.execute(f"""INSERT INTO login_states(account_id,session_state,{fields})
        SELECT account_id,state,{fields} FROM login_sessions
        ON CONFLICT(account_id) DO UPDATE SET session_state=excluded.session_state,""" +
        ",".join(f"{f}=excluded.{f}" for f in fields.split(",")))
    require_clear(c, f"""SELECT account_id,state,{fields} FROM login_sessions EXCEPT
                         SELECT account_id,session_state,{fields} FROM login_states""", "Login session mismatch")
    c.execute("DROP TABLE login_sessions")


def quota(c):
    c.execute("SET LOCAL search_path TO execution_account_observations")
    c.execute(SAMPLE_VALUE_SQL)
    # Group the entire ordered history including failures and forced observations.
    # Keep the last identity/sample of each run and the first start time.
    c.execute("""CREATE TEMP TABLE folded_quota ON COMMIT DROP AS
        WITH vals AS (
            SELECT id,provider,account_id,started_at,finished_at,
                   jsonb_build_array(forced,observation_value(sample)) AS val FROM observations
        ), boundaries AS (
            SELECT *, val IS DISTINCT FROM lag(val) OVER w AS changed
            FROM vals WINDOW w AS (PARTITION BY provider,account_id ORDER BY finished_at,id)
        ), groups AS (
            SELECT *,sum(changed::integer) OVER
                (PARTITION BY provider,account_id ORDER BY finished_at,id) AS grp FROM boundaries
        )
        SELECT id, first_value(id) OVER w AS keep, min(started_at) OVER w AS started_at
        FROM groups WINDOW w AS (PARTITION BY provider,account_id,grp ORDER BY finished_at DESC,id DESC
            ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)""")
    c.execute("UPDATE observations o SET started_at=f.started_at FROM folded_quota f "
              "WHERE o.id=f.id AND f.id=f.keep AND o.started_at IS DISTINCT FROM f.started_at")
    c.execute("DELETE FROM observations o USING folded_quota f WHERE o.id=f.id AND f.id<>f.keep")
    c.execute("DROP TABLE subscription_observations")


class _TriggerInstaller:
    """The owner installer also accepts a multi-statement DDL entry point."""

    def __init__(self, cursor):
        self.execute = self.executescript = cursor.execute


def migrate(conn):
    if conn.autocommit:
        raise ValueError("Execution migration requires the outer transaction")
    with conn.cursor(row_factory=tuple_row) as c:
        if c.execute("SELECT to_regclass('agent.current_execution_observations')").fetchone()[0] is None:
            verify(conn)
            return
        original = c.execute("SHOW search_path").fetchone()[0]
        agent(c)
        accounts(c)
        quota(c)
        harness(c)
        c.execute("SET LOCAL search_path TO execution_runtime")
        require_clear(c, "SELECT 1 FROM service_settings WHERE NOT permission_system_enabled", "Permissions are disabled")
        c.execute("UPDATE service_settings SET managed_workflow_keys="
                  "array_remove(managed_workflow_keys,'system:harness-recording:enabled')")
        c.execute("ALTER TABLE service_settings DROP COLUMN permission_system_enabled,"
                  " DROP COLUMN harness_recording_enabled, DROP COLUMN harness_recording_started_at")
        c.execute("DELETE FROM execution_store_meta WHERE key='schema_version'")
        install_change_triggers(_TriggerInstaller(c))
        install_notifications(c, (EXECUTION_STATE,))
        c.execute("SELECT set_config('search_path',%s,true)", (original,))


def verify(conn):
    with conn.cursor(row_factory=tuple_row) as c:
        for schema in HARNESSES:
            require_clear(c, f"SELECT 1 WHERE to_regnamespace('{schema}') IS NOT NULL", f"{schema} survived migration")
        retired = (
            "agent.current_execution_observations", "agent.tool_prompt_revision", "agent.agent_store_meta",
            "agent.harness_execution_facts", "agent.harness_compaction_events", "execution_runtime.harness_call_facts",
            "execution_accounts.accounts", "execution_accounts.daily_usage", "execution_accounts.backend_roles",
            "execution_account_usage.accounts", "execution_accounts.account_usage_partition_state",
            "execution_accounts.login_sessions", "execution_account_observations.subscription_observations",
        )
        for name in retired:
            if c.execute("SELECT to_regclass(%s)", (name,)).fetchone()[0] is not None:
                raise ValueError(f"{name} survived migration")
        required_columns = {
            "agent.agents": tuple("current_" + name for name, _ in current_execution.COLUMNS),
            "agent.executions": ("subscription_native_link",),
            "execution_accounts.login_states": ("state", "observed_at", "session_state", "verification_code",
                                                "verification_url", "started_at", "expires_at", "updated_at", "hook_state"),
        }
        removed_columns = {
            "agent.tool_prompt_receipts": ("revision",),
            "execution_account_usage.daily_usage": ("service",),
            "execution_runtime.service_settings": ("permission_system_enabled", "harness_recording_enabled",
                                                  "harness_recording_started_at"),
        }
        for table, columns in (required_columns | removed_columns).items():
            present = {row[0] for row in c.execute(
                "SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped",
                (table,))}
            missing = set(columns) - present if table in required_columns else set(columns) & present
            if missing:
                raise ValueError(f"Unexpected column layout in {table}: {sorted(missing)}")
        triggers = {
            "agent.executions": ["observe_execution_" + op for op in ("insert", "update", "delete")],
            "agent.execution_inputs": ["observe_input_" + op for op in ("insert", "update", "delete")],
            **{rule.table: trigger_names(rule) for rule in EXECUTION_STATE.notifications},
        }
        for table in ("executions", "execution_workers", "capacity_dispatch_state", "capacity_settings",
                      "execution_input_controls", "execution_store_meta"):
            triggers["execution_runtime." + table] = [table + "_scheduler_change"]
        for table, names in triggers.items():
            installed = {r[0] for r in c.execute(
                "SELECT tgname FROM pg_trigger WHERE tgrelid=%s::regclass AND tgenabled IN ('O','A')", (table,))}
            if not set(names) <= installed:
                raise ValueError(f"Missing triggers on {table}: {sorted(set(names)-installed)}")
        require_clear(c, "SELECT 1 FROM execution_runtime.execution_store_meta WHERE key='schema_version'",
                      "Retired execution schema version")
        require_clear(c, "SELECT 1 FROM execution_runtime.service_settings WHERE "
                      "'system:harness-recording:enabled'=ANY(managed_workflow_keys)", "Retired workflow key")
        for table in ("execution_runtime.harness_auto_policy_state", "execution_account_usage.daily_usage",
                      "execution_accounts.login_states", "agent.agents"):
            if not c.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]:
                raise ValueError(f"{table} missing after migration")
        require_clear(c, """SELECT 1 FROM agent.agents WHERE current_execution_id IS NOT NULL
            AND agent_id !~ '^resident_[0-9a-f]{12}$' LIMIT 1""", "Non-Resident observation")
        if not c.execute("""SELECT EXISTS (SELECT 1 FROM pg_index
                         WHERE indexrelid=to_regclass('agent.executions_native_link_keys_idx')
                           AND indrelid='agent.executions'::regclass AND indisvalid AND indisready)""").fetchone()[0]:
            raise ValueError("Missing native link operation-key index")
        require_clear(c, """SELECT 1 FROM agent.executions e CROSS JOIN LATERAL jsonb_each(e.subscription_native_link) r
            WHERE e.subscription_native_link IS NOT NULL AND (
                jsonb_typeof(r.value) IS DISTINCT FROM 'object'
                OR NOT r.value ?& ARRAY['created_at','session_ref','agent_id','data']
                OR jsonb_typeof(r.value->'data') IS DISTINCT FROM 'object'
                OR r.value->'data'->>'execution_id' IS DISTINCT FROM e.execution_id
            ) LIMIT 1""", "Invalid execution native link receipt")
        require_clear(c, """SELECT 1 FROM agent.agent_operations
            WHERE kind IN ('subscription_native_link','operation_relation') LIMIT 1""", "Legacy operation")
