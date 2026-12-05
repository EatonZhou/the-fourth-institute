"""Resource-owned deletion state and cleanup contributions."""

from management_common.directory.dependencies import READINESS
from management_common.state.cleanup_rpc import SERVICE_ACTORS
from management_common.state.registry import (
    Notification,
    StateDeclaration,
    Table,
)


def cleanup_resources(objects, cause):
    from management_common.tasks import store
    from . import get_resource_service

    job = store.current_attempt()
    get_resource_service().cleanup_deleted_resources(
        cause,
        kind=job["kind"],
        attempt=job["attempts"],
        actor=SERVICE_ACTORS[job["owner_service"]],
    )


def apply_cleanup(service, cause, kind, attempt, actor):
    from management_common.state import deletions
    from management_common.tasks import store
    from .registry_store import get_registry_store
    from management_portal import permission_system

    registry = get_registry_store()
    with registry.database.transaction() as conn:
        job = store.read_task(conn, kind, cause)
        if (
            not job
            or kind != "deletion-cleanup." + deletions.SERVICES[job["owner_service"]]
            or SERVICE_ACTORS[job["owner_service"]] != actor
            or job["attempts"] != attempt
            or "resource:*" not in job["payload"].get("steps", ())
            or job["state"] != "running"
            or not store.owned_attempt(conn, job)
        ):
            raise PermissionError(
                "Deletion cleanup requires its authenticated running generation"
            )
        targets = []
        for obj in sorted(
            job["payload"]["objects"], key=lambda o: (o["kind"], o["resource_id"])
        ):
            object_kind, rid = obj["kind"], obj["resource_id"]
            try:
                declared = service._identity.parse(rid).resource_type
            except ValueError:
                declared = "project" if object_kind == "project" else None
            if declared != object_kind:
                continue
            deletions._lock(conn, rid)
            marker = deletions.get(conn, object_kind, rid)
            if not marker or marker["cause"] != cause:
                continue
            if object_kind in ("lineage", "resident", "family"):
                with registry.writer(
                    object_kind, "domain_live_sources", connection=conn
                ) as writer:
                    writer.delete(object_kind, rid)
                    writer.delete("domain_live_sources", rid)
            targets.append((object_kind, rid))
        if targets:
            permission_system.unregister_resources(
                [rid for _, rid in targets], connection=conn
            )
    from .locking import mutation_projection_scope

    for object_kind, rid in targets:
        # A lease may expire after domain cleanup. Recheck the generation while
        # holding the same identity fence used by the recovery/recreation path.
        with mutation_projection_scope(rid), registry.database.transaction() as conn:
            deletions._lock(conn, rid)
            marker = deletions.get(conn, object_kind, rid)
            if marker and marker["cause"] == cause and store.owned_attempt(conn, job):
                service._index().project_unregistered(object_kind, rid)
    return {"processed": len(targets)}


REGISTRY_REVISION = Notification(
    "resource_registry.registry_collections",
    "registry",
    "collection",
    ("revision",),
    "revision",
)

PROJECT_HINT = Notification("resource_registry.project_registration_records", "project", maintained_by="project_registration_changed")
WORKSPACE_HINT = Notification("workspace.workspaces", "workspace", "workspace_id")


def install_hint(connection, rule):
    from management_common.state.registry import install_notifications
    install_notifications(connection, (StateDeclaration("resource", notifications=(rule,)),))


STATE = StateDeclaration(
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
