"""Install Execution-owned storage before admitting work or starting listeners."""

from management_common.portal_database import portal_database
from management_portal import model_api_store
from management_portal.hatg.store import ExecutionStore

from . import account_registrations
from .account_login import LoginSessionStore
from .account_observation_store import AccountObservationStore
from .account_usage_store import AccountUsageStore
from .agent_data_tables import initialize_agent_data
from .harness_auto_policy import HarnessAutoPolicyStateStore
from .harness_effectiveness import HarnessEffectivenessStore
from .harness_evolution import HarnessEvolutionStore
from .scheduler_schema import initialize_execution_store
from .service_settings import ExecutionSettings


def install_execution_schema() -> None:
    account_registrations.database().install()
    model_api_store.database().install()
    LoginSessionStore().install()
    AccountObservationStore().install()
    AccountUsageStore().install()
    with portal_database(schema="execution_runtime").install_schema() as connection:
        initialize_execution_store(connection)
        ExecutionSettings.install_tables(connection)
    with portal_database(schema="agent").install_schema() as connection:
        initialize_agent_data(connection)
    HarnessAutoPolicyStateStore().install()
    HarnessEvolutionStore().install()
    with portal_database(schema="harness_effectiveness").install_schema() as connection:
        HarnessEffectivenessStore.install_tables(connection)
    ExecutionStore(portal_database(schema="execution_instructions")).install()
