"""Resource and permission wiring for the Portal composition entrypoint."""
from functools import cache


def install_directory_move_participants():
    """Bind the Resource scope reader to Society's durable Workspace fence.

    This is process composition only. Selection and all scope operations use
    the move owner's connection; schema installation remains explicit startup.
    Society imports stay deferred so cold Resource composition has no cycle.
    """
    from management_common.directory import dependencies, move_store
    from management_common.directory.paths import DirectoryComparison, cleanup_path

    class WorkspaceMoveParticipant:
        @staticmethod
        def select(row, *, connection):
            dependencies.require_ready(connection)
            comparison = DirectoryComparison()
            return sorted({
                entry['object_id']
                for key in ('source', 'target')
                for entry in dependencies.overlaps(
                    connection, cleanup_path(row[key]), comparison=comparison, kinds=['workspace'],
                )
            })

        @staticmethod
        def prepare(operation_id, identities, *, connection):
            from .society_service.workspace_dependencies import prepare_workspace_move_scope
            return prepare_workspace_move_scope(operation_id, identities, connection=connection)

        @staticmethod
        def verify(operation_id, *, connection, identities):
            from .society_service.workspace_dependencies import verify_workspace_move_scope
            return verify_workspace_move_scope(operation_id, connection=connection, workspace_ids=identities)

        @staticmethod
        def finish(operation_id, *, connection, read_journal):
            from .society_service.workspace_dependencies import finish_workspace_move_scope
            return finish_workspace_move_scope(operation_id, connection=connection, read_journal=read_journal)

    move_store.register_move_participant('workspace', WorkspaceMoveParticipant())


@cache
def install_permission_ports():
    """Bind permission inputs without importing Resource/Society/Execution owners.

    Session-only processes use identity storage, not these business facts.
    A first business query loads the resource package's complete composition.
    """
    from .permission_system import runtime_ports

    def resource_fact(name):
        def call(*args, **kwargs):
            from . import resources  # completes the resource-owned composition
            return getattr(runtime_ports.resource_facts(), name)(*args, **kwargs)
        return call

    def society_fact(name):
        def call(*args, **kwargs):
            from . import resources  # binds both Resource and Society fact adapters
            return getattr(runtime_ports.society_facts(), name)(*args, **kwargs)
        return call

    settings = None

    def permission_enabled():
        nonlocal settings
        if settings is None:
            from .execution.service_settings import ExecutionSettings
            settings = ExecutionSettings(initialize=False)
        return settings.permission_system_enabled()

    runtime_ports.bind_permission_switch(permission_enabled)
    runtime_ports.bind_resource_facts(runtime_ports.ResourceFacts(**{
        name: resource_fact(name) for name in (
            'descriptors', 'readonly_residents', 'projects', 'registered_paths',
            'todo_owners', 'todo_creation_user', 'live_records', 'readonly_records',
        )
    }))
    runtime_ports.bind_society_facts(runtime_ports.SocietyFacts(**{
        name: society_fact(name) for name in ('execution_initiator', 'input_open', 'input_prepared')
    }))


@cache
def install_resource_and_permission_ports():
    install_directory_move_participants()
    from management_portal.permission_system.runtime_ports import bind_permission_switch
    from management_portal.resources.permission_facts_adapter import install_permission_resource_facts
    from management_portal.resources.service_ports import ResourceServicePorts, bind_resource_service_ports
    from management_portal.society_service.resource_port_adapter import install_society_resource_ports

    settings = None

    def permission_enabled():
        nonlocal settings
        if settings is None:
            from management_portal.execution.service_settings import ExecutionSettings

            settings = ExecutionSettings(initialize=False)
        return settings.permission_system_enabled()

    def execution_status(execution_id, *, include_events, include_result):
        from management_portal.execution.service import get_execution_service

        return get_execution_service().status(
            execution_id, include_events=include_events, include_result=include_result,
        )

    def resource_index():
        from management_portal.workbench.integration.resource_index_backend import get_service

        return get_service()

    def readonly_index_snapshot():
        from management_portal.society_service.shared.resource_index_store import IndexStore

        return IndexStore.readonly_authorization_snapshot()

    def install_features():
        from management_portal.feature_storage import install_feature_storage

        install_feature_storage()

    def install_index():
        from management_portal.society_service.shared.resource_index_store import install_index_schema

        install_index_schema()

    def install_workbench():
        from management_portal.workbench.store import Store

        Store().install()

    def release_resident(*, actor, resident_id, lineage_id):
        from management_portal.society_service.resident.handoff import release_resident as release

        return release(actor=actor, resident_id=resident_id, lineage_id=lineage_id)

    def resolve_application_lineage(*args, **options):
        from management_portal.workbench.integration.application_bindings import resolve_application_lineage as resolve

        return resolve(*args, **options)

    def relocate_provider_sessions(*args, **options):
        from management_portal.execution.providers.provider_session_relocation import relocate_provider_sessions as relocate

        return relocate(*args, **options)

    from management_portal.resources.semantic_search_runtime import SearchRuntime, install as install_search

    def resume_search(job, starter):
        from management_portal.society_service.runtime.shared_search_adapter import resume_pending_observation

        return resume_pending_observation(job, starter)

    def start_search(previous, current, starter):
        from management_portal.society_service.runtime.shared_search_adapter import start_refreshed_run

        return start_refreshed_run(previous, current, starter)

    def cancel_search(job, *, deleted=False):
        from management_portal.society_service.runtime.shared_search_adapter import cancel_run

        return cancel_run(job, deleted=deleted)

    def run_search(search_id, surface, generation):
        from management_portal.society_service.runtime.shared_search_adapter import run_search_job

        return run_search_job(search_id, surface, generation)

    install_search(SearchRuntime(resume_search, start_search, cancel_search, run_search))
    bind_permission_switch(permission_enabled)
    install_permission_resource_facts()
    install_society_resource_ports()
    def install_workbench_resolver(service):
        from management_portal.workbench.resource_provider import install_resolver

        return install_resolver(service)

    def install_workbench_mutation_provider(service):
        from management_portal.workbench.resource_provider import install_mutation_provider

        return install_mutation_provider(service)

    from management_portal.execution.transaction_facts import execution_owner_state
    bind_resource_service_ports(ResourceServicePorts(
        execution_owner_state=execution_owner_state,
        execution_status=execution_status,
        relocate_provider_sessions=relocate_provider_sessions,
        resolve_application_lineage=resolve_application_lineage,
        resource_index=resource_index,
        readonly_index_snapshot=readonly_index_snapshot,
        install_feature_storage=install_features,
        install_index_storage=install_index,
        install_workbench_storage=install_workbench,
        release_resident=release_resident,
        install_workbench_resolver=install_workbench_resolver,
        install_workbench_mutation_provider=install_workbench_mutation_provider,
    ))


def initialize_installed_dependencies(connection, *, check_budget=lambda: None):
    """Explicit installation composition on the caller's transaction.

    Resource owns its current directory records; Society supplies its canonical
    identity records. Normal lifecycle reads never invoke this installation.
    """
    from management_portal.resources.directory.identity_lifecycle import migrate_dependencies
    from management_portal.society_service.directory_owner import migrate_identity_directories
    return migrate_dependencies(connection, identity_source=migrate_identity_directories,
                                check_budget=check_budget)
