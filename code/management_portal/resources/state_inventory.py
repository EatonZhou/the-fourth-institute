"""Durable state and distribution policies owned by this domain."""
from dataclasses import replace
from datetime import timedelta

from management_common.directory.dependencies import READINESS
from management_common.knowledge.resource_types import KNOWLEDGE_TYPES
from management_common.state.derived import Reference
from management_common.state.registry import (
    DerivedRows, Notification, ObjectKind, StateDeclaration, Stream, StreamSource, Table,
)
from management_common.tasks.kinds import TaskKind, cleanup_kind


REGISTRY_REVISION = Notification(
    "resource_registry.registry_collections",
    "registry",
    "collection",
    ("revision",),
    "revision",
)

PROJECT_HINT = Notification("resource_registry.project_registration_records", "project", maintained_by="project_registration_changed")
WORKSPACE_HINT = Notification("workspace.workspaces", "workspace", "workspace_id",
                              ("path", "title", "summary", "owner_id", "operation_id", "updated_at", "created_by", "created_for", "created_at"))


def install_hint(connection, rule):
    from management_common.state.registry import install_notifications
    install_notifications(connection, (StateDeclaration("resource", notifications=(rule,)),))


base = StateDeclaration(
    "resource",
    tables=(
        Table("resource_registry.registry_collections", "business", "keep"),
        Table("resource_registry.deleted_identities", "history", "omit"),
        Table("workspace.workspaces", "business", "keep"),
        Table("directory_lifecycle.directory_dependency_state", "runtime", "clear"),
    ),
    notifications=(
        REGISTRY_REVISION,
        READINESS,
        WORKSPACE_HINT,
        PROJECT_HINT,
    ),
)


CREATIONS = DerivedRows("directory_lifecycle.resource_creations", "resource_id")

MOVE_REFERENCES = (
    Reference("directory_lifecycle.moves", "project", "t.owner_id=d.resource_id"),
    Reference("directory_lifecycle.moves", "resident", "t.owner_id=d.resource_id"),
    Reference("directory_lifecycle.moves", "lineage", "t.owner_id=d.resource_id"),
    Reference("directory_lifecycle.moves", "workspace", "t.owner_id=d.resource_id"),
)

STATE = replace(
    base,
    references=(*base.references, *MOVE_REFERENCES),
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
                   derived=(DerivedRows("society.resident_workspace_bindings", "workspace_id"), CREATIONS)),
        ObjectKind("paper", "resource_registry.content_directory_records",
                   derived=(DerivedRows("paper.reader_attachment_heads", "paper_id"),
                            DerivedRows("paper.reader_annotation_scopes", "paper_id"), CREATIONS)),
        *(ObjectKind(kind, "resource_registry.content_directory_records", derived=(CREATIONS,))
          for kind in ("knowledge", *KNOWLEDGE_TYPES)),
        ObjectKind("project", "resource_registry.project_registration_records", derived=(CREATIONS,)),
        ObjectKind("repo", "resource_registry.repo_records", derived=(CREATIONS,)),
        ObjectKind("tool", "resource_registry.tool_records", derived=(CREATIONS,)),
        ObjectKind("device", "resource_registry.device_records", derived=(CREATIONS,)),
    ),
    streams=(*base.streams, Stream("paper-catalog", "", "resource_id"),),
    stream_sources=(
        StreamSource("paper-catalog", "resource_release.resource_index_records", "paper_catalog_insert",
                     "INSERT", "track_indexed_paper",
                     "left(NEW.resource_id,6)='paper_'"),
        StreamSource("paper-catalog", "resource_release.resource_index_records", "paper_catalog_delete",
                     "DELETE", "track_indexed_paper",
                     "left(OLD.resource_id,6)='paper_'"),
        StreamSource("paper-catalog", "resource_release.resource_index_records", "paper_catalog_update",
                     "UPDATE", "track_indexed_paper",
                     "left(NEW.resource_id,6)='paper_' AND (NEW.record_json - '_paper_keyword_text') IS DISTINCT FROM (OLD.record_json - '_paper_keyword_text')"),
    ),
    tasks={
        **base.tasks,
        "resource.knowledge_move": TaskKind("ResourceService", timedelta(hours=24)),
        "resource-creation": TaskKind("ResourceService", timedelta(hours=24)),
        "resource-registration": TaskKind("ResourceService", timedelta(hours=24)),
        "resource-file-change": TaskKind("ResourceService", timedelta(hours=24)),
        cleanup_kind("ResourceService", directory=True): TaskKind("ResourceService", timedelta(hours=168)),
        cleanup_kind("ResourceService"): TaskKind("ResourceService", timedelta(hours=168)),
    },
)
