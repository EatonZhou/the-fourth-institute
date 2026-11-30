"""Resource-owned records; conversion to PAR facts belongs to Permission."""
from management_common.feature_contributions import contributions
from management_portal.resources import project_registry
from management_portal.permission_system.categories import accounts, categories, categories_from_users
from management_portal.permission_system.runtime_ports import PermissionRecords, ResourceFacts, bind_resource_facts
from management_portal.permission_system.access.portal_access_control import get_portal_access_store

from .collaboration_registry import CollaborationDescriptorStore
from .providers.mailbox_todo import creation_user, permission_users
from .registry_store import registered_paths
from .society_ports import society
from .workspace.store import get_workspace_store

_KINDS = ("lineage", "resident", "family")


def install_permission_resource_facts() -> None:
    bind_resource_facts(ResourceFacts(
        descriptors=CollaborationDescriptorStore,
        readonly_residents=lambda: CollaborationDescriptorStore().readonly_lists("resident")["resident"],
        projects=project_registry.projects,
        registered_paths=registered_paths,
        todo_owners=permission_users,
        todo_creation_user=creation_user,
        live_records=live_permission_records,
        readonly_records=readonly_permission_records,
    ))


def _feature_records(*, read_only):
    for _feature, records in contributions("permission.records"):
        yield from records(read_only=True) if read_only else records()


def live_permission_records(service) -> PermissionRecords:
    return PermissionRecords(
        users=get_portal_access_store().snapshot().get("users") or {},
        stored_categories=categories().all(),
        projects=project_registry.load().get("projects") or [],
        collaboration={kind: service._collaboration.list(kind) for kind in _KINDS},
        owned=society().live_resident_workspaces(),
        workspace_records=get_workspace_store().descriptors().values(),
        feature_records=_feature_records(read_only=False),
        index_snapshot=service._index().authorization_snapshot,
    )


def readonly_permission_records(*, resident_workspaces, index_snapshot) -> PermissionRecords:
    users = accounts().snapshot(read_only=True)["users"]
    return PermissionRecords(
        users=users,
        stored_categories=categories_from_users(users),
        projects=project_registry.projects_readonly(),
        collaboration=CollaborationDescriptorStore().readonly_lists(*_KINDS),
        owned=resident_workspaces(),
        workspace_records=(),
        feature_records=_feature_records(read_only=True),
        index_snapshot=index_snapshot,
    )
