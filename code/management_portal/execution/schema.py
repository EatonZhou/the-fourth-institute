"""Install Execution-owned storage before admitting work or starting listeners."""

from management_common.portal.database import portal_database
from management_portal.execution.providers import model_api_store
from management_portal.hatg.store import ExecutionStore

from .accounts import registrations as account_registrations
from .accounts.login import LoginSessionStore
from .accounts.observation_store import AccountObservationStore
from .accounts.usage_store import AccountUsageStore
from .agent_data.data_tables import initialize_agent_data, install_harness_execution_facts
from .harness.auto_policy import HarnessAutoPolicyStateStore
from .harness.effectiveness import HarnessEffectivenessStore
from .harness.evolution import HarnessEvolutionStore
from .harness.reference_index import build_indexes, install_reference_functions, reference_session
from .scheduler.schema import initialize_execution_store, install_harness_call_facts
from .service_settings import ExecutionSettings


def install_execution_schema() -> None:
    account_registrations.database().install()
    model_api_store.database().install()
    LoginSessionStore().install()
    AccountObservationStore().install()
    AccountUsageStore().install()
    with portal_database(schema="execution_runtime").install_schema() as connection:
        initialize_execution_store(connection)
        connection.execute("CREATE INDEX IF NOT EXISTS executions_pending_binding_idx "
                           "ON executions ((request_json->'session'->>'binding_id')) "
                           "WHERE result_json->>'session_binding'='pending'")
        install_harness_call_facts(connection)
        ExecutionSettings.install_tables(connection)
    agent_database = portal_database(schema="agent")
    with agent_database.install_schema() as connection:
        initialize_agent_data(connection)
        from .agent_data import current_execution
        current_execution.install(connection)
        from .resident.tool_prompt_store import DDL as tool_prompt_ddl
        connection.executescript(tool_prompt_ddl)
        install_harness_execution_facts(connection)
        install_reference_functions(connection)
    with reference_session(agent_database) as connection:
        build_indexes(connection)
    HarnessAutoPolicyStateStore().install()
    HarnessEvolutionStore().install()
    with portal_database(schema="harness_evolution").install_schema() as connection:
        HarnessEffectivenessStore.install_tables(connection)
    # Keep both old physical schemas mirrored for rolling old/new binaries;
    # the owner-local operation records its backup and row-count receipt.
    from .harness.storage_rollout import apply as apply_harness_storage_rollout
    apply_harness_storage_rollout(allow_reactivation=False)
    ExecutionStore(portal_database(schema="execution_instructions")).install()
