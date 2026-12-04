"""Retry Project-owned effects from the deletion receipt, without reauthorization.

The identity owner creates the pending marker in its deletion transaction.
Maintenance and the foreground share this worker; no paths or threads are owned
here. Each feature owns its relation mutation and each effect is idempotent.
"""
from hashlib import sha256
from copy import deepcopy
from contextlib import contextmanager

from .registry_store import get_registry_store

COLLECTION = 'project_deletions'


def status_for_actor(project_id, actor):
    """Read the original deleter's receipt only while that identity is absent.

    Removing permission facts is part of deletion. Its completion observation
    must not require permission on an object that no longer exists, nor expose
    another actor's audit or mistake a reused Project name for the old object.
    """
    from management_portal.resources import project_registry

    registry = get_registry_store()
    entry = registry.get(COLLECTION, project_id)
    if not actor or not entry or entry.get('deleted_by') != actor:
        raise KeyError(project_id)
    document = registry.get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) or {}
    if any(item.get('id') == project_id for item in document.get('projects', [])):
        raise KeyError(project_id)
    return {'project_id': project_id, 'registration_status': 'unregistered',
            **({'deletion_id': entry['deletion_id']} if entry.get('deletion_id') else {}),
            'deleted_at': entry.get('deleted_at'), 'effects': deepcopy(entry.get('effects') or {})}


def registration_release_complete(project_id):
    """Confirm the current Project owner has neither the identity nor unfinished deletion effects."""
    from management_portal.resources import project_registry

    registry = get_registry_store()
    with exclusive(project_id):
        if any(item['id'] == project_id for item in project_registry.projects_readonly()):
            return False
        _, deletions = registry.readonly_snapshot(COLLECTION)
        entry = deletions.get(project_id)
        return entry is None or entry.get('effects', {}).get('status') == 'complete'


def _permissions(entry):
    from management_portal import permission_system
    return permission_system.unregister_resources(entry['resource_ids'])


def _avatar(entry):
    from management_portal.identity.avatar_store import scope_avatar_store, scope_subject
    scope_avatar_store().delete(scope_subject('project', entry['project_id']))


def _index(entry):
    from . import get_resource_service
    index = get_resource_service()._index()
    for resource_id in entry.get('workbench_ids', ()):
        index.project_unregistered('workbench', resource_id)
    return index.project_unregistered('project', entry['project_id'])


def _effects():
    from management_common.feature_contributions import contributions
    effects = [
        *[('relation:' + feature, lambda entry, relate=relate: relate(entry['project_id']))
          for feature, relate in contributions('project.relations')],
        ('permissions', _permissions), ('avatar', _avatar),
    ]
    claimed = {name for name, _apply in effects} | {'index'}
    for feature, callbacks in contributions('project.deletion_effects'):
        for cursor, apply in callbacks.items():
            if not isinstance(cursor, str) or not cursor or cursor in claimed:
                raise ValueError(f'Duplicate or invalid Project deletion cursor from {feature}: {cursor}')
            claimed.add(cursor)
            effects.append((cursor, apply))
    return [*effects, ('index', _index)]


@contextmanager
def exclusive(project_id):
    """Serialize a name's effects and its next creation, across transactions."""
    registry = get_registry_store()
    key = int.from_bytes(sha256((registry.database.schema + ':project-effects:' + project_id).encode()).digest()[:8], 'big', signed=True)
    with registry.database.advisory_lock(key):
        yield


def run(project_id):
    return _resume_receipt(get_registry_store().get(COLLECTION, project_id))


def _resume_receipt(entry):
    from . import get_resource_service

    if not entry or not entry.get('effects') or entry['effects']['status'] == 'complete':
        return entry
    effects = get_resource_service().resume_project_deletion_effects(
        entry['project_id'], deleted_by=entry['deleted_by'], deleted_at=entry['deleted_at'],
        deletion_id=entry.get('deletion_id'))
    return {**entry, 'effects': effects}


def resume_deletion(project_id, *, deleted_by, deleted_at, deletion_id=None):
    with exclusive(project_id):
        return _resume_current(project_id, deleted_by, deleted_at, deletion_id)


def resume_scoped_deletion(project_id, *, scope_id, actor, deleted_at, deletion_id=None):
    """Resume only the committed deletion still owned by this closing lifecycle."""
    from management_common.resource.lifecycle import LifecycleStore
    with exclusive(project_id):
        lifecycle = LifecycleStore()
        scope = lifecycle.scope(scope_id)
        if (not scope or scope['state'] != 'closing' or scope['actor'] != actor
                or project_id not in lifecycle.pending(scope_id)):
            raise ValueError('Project deletion recovery requires its pending closing allocation')
        return _resume_current(project_id, actor, deleted_at, deletion_id)


def _resume_current(project_id, actor, deleted_at, deletion_id):
    """The owner holds the same name lock as creation for the entire pass."""
    from . import project_registry

    registry = get_registry_store()
    entry = registry.get(COLLECTION, project_id)
    if (not actor or not deleted_at or not entry or entry.get('project_id') != project_id
            or entry.get('deleted_by') != actor or entry.get('deleted_at') != deleted_at
            or entry.get('deletion_id') != deletion_id
            or any(row['id'] == project_id for row in project_registry.projects_readonly())):
        raise ValueError('Project deletion recovery receipt is no longer current')
    status = (entry.get('effects') or {}).get('status')
    if status == 'pending':
        return _apply_pending(registry, project_id, entry)['effects']
    if status == 'complete':
        return entry['effects']
    raise ValueError('Project deletion has no recoverable effects')


def _apply_pending(registry, project_id, entry):
    effects = entry['effects']
    effects['attempts'] += 1
    # A reader may observe the receipt while the first owner is still working.
    with registry.writer(COLLECTION) as writer:
        writer.put(COLLECTION, project_id, entry)
    for name, apply in _effects():
        if name in effects['completed']:
            continue
        try:
            effects['completed'][name] = apply(entry)
            effects['errors'].pop(name, None)
        except Exception as exc:
            effects['errors'][name] = str(exc) or type(exc).__name__
        # Save each cursor independently: one unavailable feature does not
        # discard other owners' progress. A crash repeats at most one effect.
        with registry.writer(COLLECTION) as writer:
            writer.put(COLLECTION, project_id, entry)
    effects['status'] = 'pending' if effects['errors'] else 'complete'
    with registry.writer(COLLECTION) as writer:
        writer.put(COLLECTION, project_id, entry)
    return entry


def run_pending(*, limit=100):
    """One bounded maintenance pass. Historical receipts without markers stay put."""
    entries = get_registry_store().documents(COLLECTION)
    results = []
    for project_id, entry in entries.items():
        if entry.get('effects', {}).get('status') != 'pending':
            continue
        try:
            result = _resume_receipt(entry)
            results.append({'project_id': project_id, 'effects': result['effects']})
        except Exception as exc:
            results.append({'project_id': project_id, 'error': str(exc)})
        if len(results) >= limit:
            break
    return results


def finish(contents):
    """Report the committed identity independently from file/projection progress."""
    result = {**contents, 'registration_status': 'unregistered'}
    try:
        entry = _resume_receipt(contents)
        if entry:
            result['effects'] = entry.get('effects', {})
    except Exception as exc:
        result['effects'] = {**contents.get('effects', {}), 'status': 'pending', 'error': str(exc)}
    result['unlinked'] = {name.removeprefix('relation:'): ids for name, ids in
                          result.get('effects', {}).get('completed', {}).items() if name.startswith('relation:')}
    return result
