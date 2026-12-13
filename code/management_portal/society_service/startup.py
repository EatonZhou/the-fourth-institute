"""Install Society storage before any workers or listeners start."""
from management_common.portal import release_events as portal_release_events
from management_portal.society_service import validation_timeouts as provider_validation_timeouts
from management_common.portal.database import portal_database

from .creation_intents import initialize_society_creation_schema
from .resident_context.store import ResidentContextStore
from .script_runs import store as script_runs
from .service_invocation_store import ServiceInvocationStore
from .state_store import LineageDataStore
from .templates import persistence as templates


def register_business_tasks():
    from management_common.tasks.runtime import register

    from . import background_handlers as handlers, background_tasks as tasks
    from . import creation_intents, followup_handlers, publication_tasks, service_invocation_handlers, terminal_handlers
    from .family import low_quota, maintenance, resource_projection
    from .lineage import release_events
    from .resident import deferred_restart, delivery_work, lifecycle_steps_domain, quota_rejection
    from .resident import released_executions, resource_projection as resident_projection, work_recovery
    from .runtime import context_task_handlers
    from .script_runs import worker

    lifecycle_steps_domain.register_handlers()
    resource_projection.register_handlers()
    creation_intents.register_handlers()
    register(provider_validation_timeouts.TASK_KIND, provider_validation_timeouts.wait_for_deadline,
             release_events.expire_provider_validation)
    followup_handlers.register()
    terminal_handlers.register()
    expired = publication_tasks.expired
    register(tasks.PROGRAM, handlers.run_program, expired)
    register(tasks.RESUME, handlers.resume_input, expired)
    register(tasks.RECOVERY, work_recovery.run_recovery, expired)
    register(tasks.DEFERRED_RESTART, deferred_restart.run, expired)
    register(tasks.QUOTA_REJECTION, quota_rejection.recover, expired)
    register(tasks.LOW_QUOTA, low_quota.deliver, expired)
    register(tasks.DUTY, maintenance.run, handlers.release_duty_slot, on_cancel=handlers.release_duty_slot)
    register(tasks.NOTICE, handlers.pending_notice, expired)
    register(tasks.EFFECT, handlers.cleanup, handlers.expire_cleanup)
    register(tasks.REPAIR, handlers.repair, handlers.expire_repair)
    register(publication_tasks.DELIVERY, delivery_work.run, expired)
    register(publication_tasks.RELEASE, released_executions.run, expired)
    register(publication_tasks.PROJECTION, resident_projection.run, expired)
    service_invocation_handlers.register_handlers()
    context_task_handlers.register()
    worker.register_handlers()


def install():
    portal_release_events.install()
    LineageDataStore().install()
    ResidentContextStore().install()
    ServiceInvocationStore().install()
    templates.database().install()
    script_runs.domain().install()
    from management_common.state.registry import install_notifications
    from .research_state import SCRIPTS
    with script_runs.domain().transaction() as connection:
        install_notifications(connection, (SCRIPTS,))
    provider_validation_timeouts.domain().install()
    directory = portal_database(schema='directory_lifecycle')
    with directory.install_schema() as connection:
        initialize_society_creation_schema(connection, directory.schema)
