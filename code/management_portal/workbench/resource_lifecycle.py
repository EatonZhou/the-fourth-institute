"""Resource-owned projection lifetime: release its identities and complete workflows.

Providers enqueue this owner's effects with resource unregistration. Dedicated invocation
bindings name the root resource_id; shared function roles have no such ownership.
"""
from management_portal.resources import projection_releases
from management_portal.society_service.resident import handoff as resident_handoff


class ResourceProjectionCleanup:
    """Run a bounded recovery pass or replay the requested resource deletions."""

    def pending(self):
        return projection_releases.pending()

    def run_pending(self, *, resource_ids=None, limit=100, task_id=None):
        if limit <= 0:
            return []
        identifiers = (dict.fromkeys(resource_ids) if resource_ids is not None
                       else projection_releases.ready_ids(limit))
        outcomes = []
        for resource_id in identifiers:
            outcome = projection_releases.consume(resource_id, release_resource, task_id=task_id)
            if outcome is not None:
                outcomes.append(outcome)
                if len(outcomes) >= limit:
                    break
        return outcomes


def finish_resource_releases(resource_ids):
    # An explicit deletion receipt covers every requested object, including
    # reviews past the default recovery batch. Never scan unrelated records.
    requested = tuple(resource_ids)
    outcomes = ResourceProjectionCleanup().run_pending(resource_ids=requested, limit=len(requested))
    return [{"resource_id": item["resource_id"], "error": item["error"]}
            for item in outcomes if item["status"] in {"retry", "failed"}]


def release_resource(resource_id: str, *, actor: str) -> set[str]:
    """A deleted resource owns all users' discussions, for every resource type."""
    entries = resident_handoff.invocation_associations().list_namespace(
        resident_handoff.INVOCATION_ASSOCIATION_NAMESPACE)
    from .personal_bindings import personal_scope
    # Paper personal histories survive material deletion, including references
    # still awaiting their owner's explicit association export.
    selected = {entry['value']['resident_id']: entry['value'] for entry in entries
                if not personal_scope(entry.get('key', ''))
                and (entry['value'].get('metadata') or {}).get('resource_id') == resource_id
                and entry['value'].get('resident_id')}
    for entry in entries:
        value = entry['value']
        if value.get('resident_id') not in selected:
            continue
        if personal_scope(entry.get('key', '')):
            raise ValueError('Discussion Resident is still bound to a personal history')
        if (value.get('metadata') or {}).get('resource_id') != resource_id:
            raise ValueError('Discussion Resident is still bound to another resource')
    for rid, value in selected.items():
        app_id = (value.get('metadata') or {}).get('workbench_id')
        from management_portal.resources.directory.registrations import is_deleted
        # A Workbench can be removed in the same Project transaction as the
        # discussed resource. Its roles are already absent: requiring a read
        # of that deleted app would keep the release outbox pending forever.
        # A denied or unavailable live app still fails and retains the retry.
        if app_id and not is_deleted(app_id):
            from .service import get_service
            service = get_service()
            app = service.store.get(app_id, actor)
            role = value['metadata']['workbench_role']
            if any(member == rid and name != role for binding in app['bindings'].values()
                   for name, member in binding.get('residents', {}).items()):
                raise ValueError('Discussion Resident is still bound to another workbench role')
            roles = {role: rid}
            released = service.release_roles(app, actor, roles)
            if released and rid in released:
                continue
        # WorkflowBindings resolves current membership once, and uses the
        # recorded Lineage only to finalize a deletion after a lost response.
        resident_handoff.release_resident(actor=actor, resident_id=rid, lineage_id=value['lineage_id'])
    return set(selected)
