"""Durable state and distribution policies owned by this domain."""
from dataclasses import replace

from management_common.state.registry import DerivedRows, ObjectKind, Stream, Table
from .state_declaration import STATE as base


STATE = replace(
    base,
    tables=(*base.tables,
        Table("portal_ui.mailbox_todos", "business", "clear"),
        Table("resource_registry.content_directory_records", "business", "keep"),
        Table("resource_registry.discovery_descriptors", "business", "keep"),
        Table("resource_registry.domain_live_records", "business", "keep"),
        Table("resource_registry.project_registration_records", "business", "keep"),
        Table("resource_registry.repo_records", "business", "keep"),
        Table("resource_registry.resource_type_state", "business", "keep"),
        Table("resource_registry.tool_records", "business", "keep"),
        Table("resource_registry.aibackend_records", "business", "clear"),
        Table("resource_registry.device_records", "business", "clear"),
        Table("resource_registry.content_changes", "history", "clear"),
        Table("resource_registry.knowledge_move_records", "history", "clear"),
        Table("resource_registry.projection_release_records", "history", "clear"),
        Table("resource_registry.registration_control_records", "runtime", "clear"),
        Table("resource_release.resource_index_adapters", "cache", "clear"),
        Table("resource_release.resource_index_records", "cache", "clear"),
        Table("directory_lifecycle.artifacts", "business", "clear"),
        Table("directory_lifecycle.directory_dependencies", "business", "clear"),
        Table("directory_lifecycle.claims", "runtime", "clear"),
        Table("directory_lifecycle.directory_dependency_dirty", "runtime", "clear"),
        Table("directory_lifecycle.moves", "runtime", "clear"),
        Table("directory_lifecycle.path_reservations", "runtime", "clear"),
        Table("directory_lifecycle.resource_creations", "runtime", "clear"),
    ),
    objects=(*base.objects,
        ObjectKind("workspace", "workspace.workspaces",
                   derived=(DerivedRows("society.resident_workspace_bindings", "workspace_id"),)),
        ObjectKind("paper", "resource_registry.content_directory_records"),
        ObjectKind("knowledge", "resource_registry.content_directory_records"),
        ObjectKind("project", "resource_registry.project_registration_records"),
        ObjectKind("repo", "resource_registry.repo_records"),
        ObjectKind("tool", "resource_registry.tool_records"),
        ObjectKind("device", "resource_registry.device_records"),
    ),
    streams=(*base.streams, Stream("paper-catalog", ("resource_release.resource_index_records",), "", "resource_id"),),
    tasks=(*base.tasks, "resource-creation", "resource-registration", "resource-file-change",
           "directory-cleanup.resource", "deletion-cleanup.resource"),
)
