"""Production composition of Society-owned Resource and permission operations."""
from management_portal import society_service
from management_portal.permission_system.runtime_ports import SocietyFacts, bind_society_facts
from management_portal.resources.society_ports import SocietyResourcePorts, bind_society_resource_ports


def _live_resident_workspaces():
    from .state_store import get_lineage_data_store

    with get_lineage_data_store().database.read() as connection:
        rows = connection.execute(
            "SELECT resident_id, owned_workspace_id FROM residents "
            "WHERE deleted_at IS NULL AND owned_workspace_id IS NOT NULL"
        ).fetchall()
    return {row["resident_id"]: row["owned_workspace_id"] for row in rows}


def _unregister_workspace(resource_id, *, actor, authorize, preserve_files=False):
    from .resident.workspace_deletion import unregister_workspace
    from .state_store import get_lineage_data_store

    with get_lineage_data_store().database.transaction() as connection:
        return unregister_workspace(resource_id, connection=connection, actor=actor,
                                    authorize=authorize, preserve_files=preserve_files)


def _read_only_workspaces():
    return society_service.get_society_service().projection.list_permission_resident_workspaces()


def _input_open(resident_id, message_id):
    return society_service.get_society_service().resident.is_resident_input_open(
        resident_id=resident_id, message_id=message_id) is True


def _input_prepared(resident_id, message_id, issuer):
    return society_service.get_society_service().resident.is_resident_input_open_for_issuer(
        resident_id=resident_id, message_id=message_id, issuer=issuer) is True


def _describe_lineage_change_permissions(arguments, *, actor):
    return society_service.get_society_service().lineage.describe_lineage_change_permissions(arguments, actor=actor)


def _rename_project(project_id, new_project_id, actor, *, dry_run, entry):
    return society_service.get_society_service().project.rename_project(
        project_id, new_project_id, actor, dry_run=dry_run, entry=entry)


def install_society_resource_ports() -> None:
    """Bind operations before serving instructions, without opening domain state."""
    # Binding ports must not import business owners: Society may be importing
    # its shared Resource exceptions while this composition is first reached.
    from importlib import import_module

    def deferred(module, name):
        def call(*args, **kwargs):
            return getattr(import_module(module, __package__), name)(*args, **kwargs)
        return call

    live_projection = deferred('.business_fact_views', 'live_projection')
    project_resources = deferred('.business_fact_views', 'project_resources')
    projection_transaction = deferred('.business_fact_views', 'projection_transaction')
    file_reaches = deferred('.lineage.access_policy', 'file_reaches')
    hidden_private_ids = deferred('.lineage.access_policy', 'hidden_private_ids')
    is_personal_lineage = deferred('.lineage.access_policy', 'is_personal_lineage')
    workspace_reaches = deferred('.lineage.access_policy', 'workspace_reaches')
    lineage_folder = deferred('.lineage.locations', 'lineage_folder')
    parse_program_resource_suffix = deferred('.lineage.program_addresses', 'parse_program_resource_suffix')
    execution_initiator = deferred('.resident.work_origin', 'execution_initiator')
    migrate_selections = deferred('.resident.tool_selection_migration', 'migrate_selections')

    bind_society_facts(SocietyFacts(execution_initiator, _input_open, _input_prepared))
    bind_society_resource_ports(SocietyResourcePorts(
        file_reaches=file_reaches,
        workspace_reaches=workspace_reaches,
        hidden_private_ids=hidden_private_ids,
        is_personal_lineage=is_personal_lineage,
        lineage_folder=lineage_folder,
        parse_program_resource_suffix=parse_program_resource_suffix,
        lineage_program_projection=lambda lineage_id, suffix: (
            society_service.get_society_service().lineage.get_lineage_program_resource_projection(lineage_id, suffix)
        ),
        resident_projection=lambda resident_id: (
            society_service.get_society_service().resident.get_resident_resource_projection(resident_id)
        ),
        lineage_projection=lambda lineage_id: (
            society_service.get_society_service().lineage.get_lineage_resource_projection(lineage_id)
        ),
        family_projection=lambda family_id: (
            society_service.get_society_service().lineage.get_family_resource_projection(family_id)
        ),
        unregister_workspace=_unregister_workspace,
        project_resources=project_resources,
        projection_transaction=projection_transaction,
        live_projection=live_projection,
        live_resident_workspaces=_live_resident_workspaces,
        readonly_resident_workspaces=_read_only_workspaces,
        provision_project_principal=lambda project_id, actor: (
            society_service.get_society_service().lineage.provision_project_principal(project_id, actor)
        ),
        get_resident=lambda resident_id, actor: society_service.get_society_service().resident.get_resident(resident_id, actor),
        project_teams=lambda project_ids, actor: society_service.get_society_service().project.project_teams(project_ids, actor),
        delete_project=lambda project_id, actor: society_service.get_society_service().project.delete_project(project_id, actor),
        rename_project=_rename_project,
        describe_lineage_change_permissions=_describe_lineage_change_permissions,
        migrate_tool_selections=migrate_selections,
    ))
