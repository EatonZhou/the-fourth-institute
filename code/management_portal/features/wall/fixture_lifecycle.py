"""WALL owns both the test registration and the durable proof of its removal."""
from pathlib import Path

from management_common.resource.lifecycle import LifecycleStore, current_lifecycle
from . import store


def enlist(connection, key, parent):
    scope = current_lifecycle()
    if not scope:
        return
    lifecycle = LifecycleStore()
    lifecycle.assert_open(scope, connection=connection)
    # The generic allocation table has one namespace. Never co-opt a Portal
    # Project of the same name or transfer an allocation from another scope.
    from management_portal.resources import project_registry
    if any(row['id'] == key for row in project_registry.projects_readonly()):
        raise ValueError('WALL fixture ID collides with a registered Portal Project')
    lifecycle.prepare_name_reuse(key, connection=connection)
    allocation = connection.execute(
        f'INSERT INTO "{lifecycle.db.schema}".allocations AS a(resource_id,scope_id) VALUES (%s,%s) '
        'ON CONFLICT(resource_id) DO UPDATE SET released=FALSE WHERE a.scope_id=excluded.scope_id '
        'RETURNING scope_id', (key, scope)).fetchone()
    if allocation is None:
        raise ValueError('WALL fixture allocation belongs to another scope')
    connection.execute(
        'INSERT INTO wall_fixture_registrations(scope_id,wall_id,project_id) VALUES (%s,%s,%s) '
        'ON CONFLICT(scope_id,wall_id) DO UPDATE SET project_id=excluded.project_id,unregister_audit_id=NULL',
        (scope, key, parent))


def _registration(scope, key, legacy_parent):
    """Read the live registration and its owner-issued audit in one snapshot."""
    sql = """
        SELECT p.project_id AS live_parent, f.scope_id AS live_scope,
               a.audit_id,a.project_id,a.actor,a.authority
        FROM (SELECT 1) anchor
        LEFT JOIN wall_projects p ON p.id=%s
        LEFT JOIN wall_fixture_registrations f ON f.wall_id=p.id AND f.unregister_audit_id IS NULL
        LEFT JOIN LATERAL (
            SELECT audit.* FROM wall_unregister_audit audit
            LEFT JOIN wall_fixture_registrations r ON r.unregister_audit_id=audit.audit_id
            WHERE audit.wall_id=%s AND (r.scope_id=%s OR
                (%s::text IS NOT NULL AND audit.project_id=%s AND r.scope_id IS NULL
                 AND audit.authority='orphan_shared_admin'))
            ORDER BY audit.audit_id DESC LIMIT 1
        ) a ON TRUE
    """
    with store.database().read() as connection:
        return dict(connection.execute(sql, (key, key, scope, legacy_parent, legacy_parent)).fetchone())


def release(scope_id, actor, pending, *, content, root_key, original_registration, confirm_legacy=False, timeout=30):
    from . import backend

    with store.database().read() as connection:
        rows = connection.execute(
            'SELECT wall_id,project_id FROM wall_fixture_registrations WHERE scope_id=%s',
            (scope_id,)).fetchall()
    owned = {r['wall_id']: r['project_id'] for r in rows if r['wall_id'] in pending or (confirm_legacy and r['wall_id'] == root_key)}
    legacy = None
    if (root_key in pending or confirm_legacy) and root_key not in owned:
        legacy = original_registration()
        owned[root_key] = legacy['project_id']
    # Older strict-child registrations had no generation link. Accept only a
    # live match under this scope's private root and bind its removal receipt.
    unknown = set(pending).difference(owned)
    if unknown:
        with store.database().read() as db:
            older = db.execute(
                'SELECT a.wall_id FROM wall_unregister_audit a LEFT JOIN wall_fixture_registrations f '
                'ON f.unregister_audit_id=a.audit_id WHERE a.wall_id=ANY(%s) AND f.scope_id IS NULL '
                'UNION SELECT id FROM wall_projects WHERE id=ANY(%s)', (list(unknown), list(unknown))).fetchall()
        unknown = {r[0] for r in older}
    if not owned and not unknown:
        return []
    lifecycle = LifecycleStore()
    scope = lifecycle.scope(scope_id)
    if (not scope or scope['actor'] != actor or scope['state'] not in {'closing', 'complete'}
            or (scope['state'] == 'complete' and pending)):
        raise ValueError('WALL fixture cleanup requires its original closing scope and actor')
    for key in sorted(unknown):
        with backend.exclusive_file_lock(backend.WALL_LOCK_ROOT / f'project-{backend.digest(key)}.lock'):
            # The lock fences unregistration while the live owner's identity
            # is checked. This link records provenance, never a completed release.
            with backend._state_store().transaction() as db:
                try:
                    row = backend.project(key, actor)
                except KeyError as exc:
                    raise ValueError(f'{key}: previous WALL audit has no matching scope proof') from exc
                path = Path(row['root'])
                prior = db.execute(
                    'SELECT 1 FROM wall_unregister_audit WHERE wall_id=%s LIMIT 1', (key,)).fetchone()
                if (prior or path == content or path.resolve() != path or not path.is_relative_to(content)
                        or key != 'project-' + backend.digest(str(path))
                        or key not in lifecycle.pending(scope_id)):
                    raise ValueError(f'{key}: original WALL allocation and directory are required')
                db.execute('INSERT INTO wall_fixture_registrations(scope_id,wall_id,project_id) '
                           'VALUES (%s,%s,%s) ON CONFLICT(scope_id,wall_id) DO NOTHING',
                           (scope_id, key, row['project_id']))
                owned[key] = row['project_id']
    receipts = []
    for key, parent in owned.items():
        legacy_parent = parent if legacy and legacy['id'] == key else None

        def still_owned():
            state = _registration(scope_id, key, legacy_parent)
            if state['live_parent'] is None:
                return False
            if state['live_scope'] == scope_id:
                return True
            if legacy_parent and state['live_scope'] is None and state['live_parent'] == legacy_parent:
                # This untyped generation belongs to the administrator's orphan
                # recovery. Do not touch the workspace or try a Portal deletion.
                raise ValueError(f'{key}: await UnregisterWallProject with orphaned_project_id={legacy_parent}')
            raise ValueError(f'{key}: WALL registration was replaced')

        if still_owned():
            if key not in pending:
                raise ValueError(f'{key}: settled WALL key is registered again')
            backend.release_test_project(key, actor, timeout=timeout, verify=still_owned)
        state = _registration(scope_id, key, legacy_parent)
        if (state['live_parent'] is not None or not state['audit_id']
                or not backend.test_project_absent(key, actor)):
            raise ValueError(f'{key}: WALL unregister audit and authenticated absence are required')
        receipts.append({'wall_id': key, 'scope_id': scope_id, 'project_id': state['project_id'],
                         'actor': state['actor'], 'authority': state['authority'],
                         'audit_id': state['audit_id'], 'registered': False})
    return receipts
