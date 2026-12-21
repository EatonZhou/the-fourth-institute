"""Resource-owned records; conversion to PAR facts belongs to Permission."""
from collections.abc import Mapping

from management_common.feature_contributions import contributions
from management_portal.resources import mailbox_todos, project_registry
from management_portal.permission_system.categories import accounts, categories_from_users
from management_portal.permission_system.runtime_ports import (
    PermissionRecords, ResourceFacts, UserScope, UserScopeReader, bind_resource_facts,
)
from management_portal.permission_system.access.portal_access_control import get_portal_access_store

from .collaboration_registry import CollaborationDescriptorStore
from .providers import mailbox_todo
from .registry_store import registered_paths
from .society_ports import society
from .workspace.store import get_workspace_store

_KINDS = ("lineage", "resident", "family")


_TODO_ITEM_ARGUMENTS = {
    "ResolveResource": "address",
    "ReadResource": "address",
    "UpdateResource": "resource_id",
    "UnregisterResource": "resource_id",
}


def _todo_recipient(arguments):
    if arguments.get("resource_type") != mailbox_todos.RESOURCE_TYPE:
        return None

    def recipient(caller):
        fields = arguments.get("fields")
        if not isinstance(fields, Mapping):
            raise ValueError("Todo fields must be an object")
        return mailbox_todo.creation_user(caller, fields)

    return UserScope(recipient=recipient)


def _todo_list(arguments):
    if arguments.get("resource_type") != mailbox_todos.RESOURCE_TYPE:
        return None
    return UserScope(recipient=lambda _caller: mailbox_todos.validate_user_id(arguments.get("user_id")))


def user_scopes(instruction: str) -> UserScopeReader:
    """Bind the operation once. Recipient errors belong to individual calls."""
    parameter = _TODO_ITEM_ARGUMENTS.get(instruction)
    if parameter:
        def identify(arguments):
            value = arguments.get(parameter)
            if isinstance(value, str):
                root = value.partition("/")[0]
                if mailbox_todos.ID_PATTERN.fullmatch(root):
                    return UserScope(resource_id=root)
            return None
    elif instruction == "RegisterResource":
        identify = _todo_recipient
    elif instruction == "SearchResources":
        identify = _todo_list
    else:
        raise ValueError(f"No user scope reader for {instruction}")
    return UserScopeReader(identify, mailbox_todo.permission_users)


def install_permission_resource_facts() -> None:
    bind_resource_facts(ResourceFacts(
        descriptors=CollaborationDescriptorStore,
        readonly_residents=lambda: CollaborationDescriptorStore().readonly_lists("resident")["resident"],
        projects=project_registry.projects,
        registered_paths=registered_paths,
        user_scopes=user_scopes,
        live_records=live_permission_records,
        readonly_records=readonly_permission_records,
    ))


def _feature_records(*, read_only):
    for _feature, records in contributions("permission.records"):
        yield from records(read_only=True) if read_only else records()


def _live_index_snapshot(read):
    from .deleted_identity_boundary import deleted_resource_keys
    snapshot = read()
    records = snapshot.get("records") or []
    deleted = deleted_resource_keys((row["resource_type"], row["resource_id"]) for row in records)
    return {**snapshot, "records": [row for row in records if (row["resource_type"], row["resource_id"]) not in deleted]}


def live_permission_records(service) -> PermissionRecords:
    users = get_portal_access_store().snapshot()["users"]
    return PermissionRecords(
        users=users,
        stored_categories=categories_from_users(users),
        projects=project_registry.projects(),
        collaboration={kind: service._collaboration.list(kind) for kind in _KINDS},
        owned=society().live_resident_workspaces(),
        workspace_records=get_workspace_store().descriptors().values(),
        feature_records=_feature_records(read_only=False),
        index_snapshot=lambda: _live_index_snapshot(service._index().authorization_snapshot),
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
        index_snapshot=lambda: _live_index_snapshot(index_snapshot),
    )
