"""ResourceService projection of committed SocietyService collaboration objects."""
from __future__ import annotations

from .society_ports import society

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Iterable

from .timing import current as current_timer, timed

if TYPE_CHECKING:
    from .service import ResourceService


# A collaboration bundle that takes longer is reported with its step timings.
SLOW_COLLABORATION_SYNC_SECONDS = 0.5


@timed
def sync_collaboration_resources(
    service: "ResourceService",
    resources: Iterable[Mapping[str, Any]],
    *, domain_identity: str = "",
) -> dict[str, Any]:
    if domain_identity not in {"", "society-service"}:
        raise PermissionError("Internal domain projection identity required")
    timer = current_timer()
    prepared: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in resources:
        if not isinstance(item, Mapping):
            raise ValueError("collaboration resources must be objects")
        descriptor = item.get("descriptor")
        if set(item) != {"descriptor"} or not isinstance(descriptor, Mapping):
            raise ValueError("collaboration projection requires only a descriptor object")
        clean_descriptor = service._collaboration.normalize(descriptor)
        resource_id = clean_descriptor["resource_id"]
        if resource_id in seen:
            raise ValueError(
                f"collaboration bundle contains duplicate resource_id: {resource_id}"
            )
        seen.add(resource_id)
        prepared.append(clean_descriptor)
    if not prepared:
        raise ValueError("collaboration bundle must contain at least one resource")
    mark = timer.add("prepare", timer.started)

    results: list[dict[str, Any]] = []
    notifications: list[tuple[str, str]] = []
    from management_common.state import deletions
    from management_portal import permission_system
    with society().projection_transaction(prepared, service._collaboration._registry) as connection, \
            service._collaboration.projection_scope(connection=connection) as writer:
        # Validate all deletion/Workspace lifecycle events before any live
        # domain metadata. Invalid mixed bundles never partially commit.
        if any(descriptor["resource_id"].startswith("workspace_") for descriptor in prepared):
            raise ValueError("Workspace mutations belong to the Workspace store")
        for descriptor in prepared:
            rid=descriptor["resource_id"]
            kind=service._identity.parse(rid).resource_type
            if descriptor["status"]=="deleted":
                deletion=deletions.get(connection,kind,rid)
                if domain_identity!="society-service" or not deletion:
                    raise PermissionError("Deletion projection requires the authentic deleting owner and committed deletion")
                # Only the committed identity may determine the generation and title.
                from datetime import datetime
                instant=datetime.fromisoformat(descriptor["deleted_at"].replace("Z","+00:00"))
                if deletion["deleted_at"]!=instant:
                    raise ValueError("Deletion projection generation differs")
                writer.delete(kind,rid)
                writer.delete("domain_live_sources",rid)
                permission_system.unregister_resources([rid],connection=connection)
                saved={**descriptor,"title":deletion["title"] or rid}
                changed=True
            else:
                accepted=writer.get("domain_live_sources",rid)
                event=accepted if accepted==descriptor else descriptor
                projected=society().live_projection(event,writer,service._collaboration)
                saved,changed=service._collaboration.put_with_change(projected,writer=writer)
                permissions_changed=permission_system.sync_resource(saved,resource_type=kind,connection=connection)
                changed=changed or permissions_changed
                if accepted!=descriptor:
                    writer.put("domain_live_sources",rid,descriptor)
            if changed:
                notifications.append((rid,kind))
            results.append({"resource_id":rid,"descriptor":saved})
        mark = timer.add("descriptor", mark)

    # A retry after a projection failure must repair the committed descriptor
    # even when put_with_change now reports no domain change.
    for result in results:
        resource_id = result["resource_id"]
        resource_type = service._identity.parse(resource_id).resource_type
        try:
            if result["descriptor"]["status"]=="deleted":
                service._index().project_unregistered(resource_type,resource_id)
            else:
                service._index().project_updated(resource_type, {"resource_id": resource_id})
        except Exception as exc:
            from management_common.operation.errors import failure_payload
            from .errors import ResourceOperationError
            raise ResourceOperationError(
                "resource.mutation_post_commit_failed", str(exc), 500,
                details={"domain_committed": True, "resource_id": resource_id,
                         "resource_type": resource_type, "stage": "index_projection",
                         "cause": failure_payload(exc)},
            ) from exc
    timer.add("index_projection", mark)
    timer.report_if_slow(
        "collaboration sync", SLOW_COLLABORATION_SYNC_SECONDS,
        resources=len(prepared), changed=len(notifications),
    )

    return {
        "schema": "tfi.collaboration-sync-result.v1",
        "resources": results,
    }


def rewrite_project_links(connection, old_id, *, apply, changed_scope, canonical_links):
    """Enlist only live Project associations in the caller's rename transaction."""
    from contextlib import nullcontext
    from .registry_store import RegistryWriter, get_registry_store

    kinds = ('resident', 'lineage', 'family')
    registry = get_registry_store()
    context = (registry.writer(*kinds, connection=connection) if apply else
               nullcontext(RegistryWriter(connection, kinds, registry.database.schema)))
    changed = {}
    with context as writer:
        candidates = [value for kind in kinds for value in writer.documents(kind).values()
                      if value.get('status') != 'deleted' and
                      (old_id in value.get('project_ids', []) or changed_scope(value))]
        with (society().projection_transaction(candidates, registry) if apply else nullcontext(connection)):
            for before, project_ids, scope_ids in canonical_links(candidates):
                after = {**before, 'project_ids': project_ids}
                if scope_ids is not None:
                    attrs = before['attributes']
                    after['attributes'] = {**attrs, 'principal_hierarchy': {
                        **attrs['principal_hierarchy'], 'scope_ids': scope_ids}}
                if after != before:
                    rid = before['resource_id']
                    kind = rid.split('_', 1)[0]
                    if apply:
                        writer.put(kind, rid, after)
                    changed.setdefault(kind, set()).add(rid)
    return changed
