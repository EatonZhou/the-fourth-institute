"""Install Society storage before any workers or listeners start."""
from management_common.portal import release_events as portal_release_events; from management_common.provider import validation_timeouts as provider_validation_timeouts
from management_common.portal.database import portal_database

from .creation_intents import initialize_society_creation_schema
from .resident_context.store import ResidentContextStore
from .script_runs import store as script_runs
from .service_invocation_store import ServiceInvocationStore
from .state_store import LineageDataStore
from .templates import persistence as templates


def register_business_tasks():
    from . import creation_intents, followup_tasks, publication_tasks, service_invocation_tasks, terminal_outbox
    from .runtime import context_task_handlers
    from .script_runs import worker

    creation_intents.register_handlers()
    followup_tasks.register()
    terminal_outbox.register()
    publication_tasks.register()
    service_invocation_tasks.register_handlers()
    context_task_handlers.register()
    worker.register_handlers()


def install():
    portal_release_events.install()
    LineageDataStore().install()
    ResidentContextStore().install()
    ServiceInvocationStore().install()
    templates.database().install()
    script_runs.domain().install()
    provider_validation_timeouts.domain().install()
    directory = portal_database(schema='directory_lifecycle')
    with directory.install_schema() as connection:
        initialize_society_creation_schema(connection, directory.schema)
