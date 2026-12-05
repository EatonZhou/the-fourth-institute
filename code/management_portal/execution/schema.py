"""Install Execution-owned storage before admitting work or starting listeners."""

from management_common.portal.database import portal_database
from management_portal.execution.providers import model_api_store
from management_portal.hatg.store import ExecutionStore

from .accounts import registrations as account_registrations
from .accounts.login import LoginSessionStore
from .accounts.observation_store import AccountObservationStore
from .accounts.usage_store import AccountUsageStore
from .agent_data.data_tables import initialize_agent_data
from .harness.auto_policy import HarnessAutoPolicyStateStore
from .harness.reference_index import build_indexes, install_reference_functions
from .scheduler.schema import initialize_execution_store
from .service_settings import ExecutionSettings


def install_execution_schema() -> None:
    account_registrations.database().install()
    model_api_store.database().install()
    from management_common.state.registry import install_notifications
    from .state import CATALOG_STATE, AGENT_CACHE
    LoginSessionStore().install()
    AccountObservationStore().install()
    AccountUsageStore().install()
    with portal_database(schema="execution_runtime").install_schema() as connection:
        initialize_execution_store(connection)
        connection.execute("CREATE INDEX IF NOT EXISTS executions_pending_binding_idx "
                           "ON executions ((request_json->'session'->>'binding_id')) "
                           "WHERE result_json->>'session_binding'='pending'")
        ExecutionSettings.install_tables(connection)
        install_notifications(connection, (CATALOG_STATE,))
    agent_database = portal_database(schema="agent")
    with agent_database.install_schema() as connection:
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init', 0))")
        new_store = not connection.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_schema=current_schema() LIMIT 1"
        ).fetchone()
        initialize_agent_data(connection)
        if new_store:
            connection.execute("ALTER TABLE provider_sessions ADD COLUMN usage_counted_until timestamptz")
            connection.execute("ALTER TABLE agents ADD CONSTRAINT subagent_has_parent "
                               "CHECK(sequence_kind <> 'subagent_trace' OR parent_agent_id IS NOT NULL)")
        from .resident.tool_prompt_store import DDL as tool_prompt_ddl
        connection.executescript(tool_prompt_ddl)
        install_reference_functions(connection)
        install_notifications(connection, (AGENT_CACHE,))
    build_indexes(agent_database)
    HarnessAutoPolicyStateStore().install()
    ExecutionStore(portal_database(schema="execution_instructions")).install()
