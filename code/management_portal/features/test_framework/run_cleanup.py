"""Finish the run's allocation scopes through normal product deletion owners."""

from management_common.resource.lifecycle import LifecycleStore
from management_common.directory.retention import enqueue_directory_cleanup
from management_portal.hatg.contracts import InstructionError


def delete_script_run(identifier):
    from management_portal.society_service.script_runs import store, service, runtime
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    record = store.get(identifier)
    if record is None:
        return
    service.cancel(identifier, record['caller_id'], lineage_id=record['lineage_id'])
    queue = get_directory_cleanup_store()
    with store.domain().transaction() as connection:
        queue.lock(connection)
        row = connection.execute('SELECT status FROM runs WHERE script_run_id=%s FOR UPDATE', (identifier,)).fetchone()
        if row and row['status'] not in service.TERMINAL:
            raise RuntimeError('Test ScriptRun has not stopped')
        connection.execute('DELETE FROM runs WHERE script_run_id=%s', (identifier,))
        enqueue_directory_cleanup(runtime.RUN_ROOT / identifier, owner_id=identifier, operation_id='test-end:' + identifier,
                      actor='directory-retention', connection=connection)


def finish_run(run_id):
    store = LifecycleStore()
    # Concurrent maintenance/UI retries must not mistake another finisher's
    # exclusive seal for a still-running request or repeat domain deletion.
    with store.db.advisory_lock(store.lock_key('finish-run:' + run_id)):
        return _finish_run(store, run_id)


def finish_closing_scopes(run_id):
    """Retry closed cases without terminating other cases of a live Campaign."""
    store = LifecycleStore()
    with store.db.advisory_lock(store.lock_key('finish-run:' + run_id)):
        return _finish_run(store, run_id, finalize_run=False)


def _finish_run(store, run_id, *, finalize_run=True):
    from .tau_fixtures import _release_resource, release_scoped_wall, resource_release_order
    from management_common.directory.retention import RetentionStore
    from management_portal.resources.creation import finish_scope_creations

    released, errors, completed_scopes = [], [], []
    creation_errors = []
    # Sealing admits late allocations; it does not grant deletion permission.
    # A refused object stays pending, but gets only one attempt in this pass.
    # Keep this local so a later pass rechecks changed authorization normally.
    denied = {}
    wall_receipts = []
    def release_scope(scope):
        receipts = release_scoped_wall(store, scope)
        wall_receipts.extend(receipts)
        released.extend(r['wall_id'] for r in receipts)
        resources = sorted(store.pending(scope['id']), key=resource_release_order)
        failures = []
        for resource_id in resources:
            if resource_id in denied:
                failures.append(denied[resource_id])
                continue
            try:
                key = f"test-release:{scope['id']}:{resource_id}"
                _release_resource(resource_id, key)
                store.released(scope['id'], resource_id)
                released.append(resource_id)
            except Exception as error:
                failure = f'{resource_id}: {error}'
                failures.append(failure)
                if (isinstance(error, InstructionError)
                        and error.commit_state == 'not_committed'
                        and (error.code == 'instruction.forbidden'
                             or error.code == 'instruction.not_found'
                             and error.details.get('reason') == 'no_permit')):
                    denied[resource_id] = failure
        return failures

    for scope in store.for_run(run_id):
        if not finalize_run and scope['state'] != 'closing':
            continue
        store.request_close(scope['id'])
        # Stop owned work before asking for the exclusive seal. Otherwise a
        # long-running child can hold its allocation lease forever while cleanup
        # waits for that same child to finish by itself.
        try:
            initial_errors = release_scope(scope)
        except Exception as error:
            errors.append(f"{scope['id']}: {error}")
            continue
        try:
            store.seal(scope['id'], timeout=0)
        except Exception as error:
            errors.extend(initial_errors)
            errors.append(f"{scope['id']}: {error}")
            continue
        # Domain deletion terminates owned work before unregistering objects.
        # Fixed module Residents are members, not newly allocated objects.
        # Include allocations from in-flight calls that completed during stop.
        try:
            errors.extend(release_scope(scope))
        except Exception as error:
            errors.append(f"{scope['id']}: {error}")
            continue
        try:
            failures = finish_scope_creations(scope['id'])
        except Exception as error:
            failures = [f"{scope['id']}: {error}"]
        creation_errors.extend(failures)
        if not failures and not store.pending(scope['id']):
            completed_scopes.append(scope['id'])
    retention = RetentionStore()
    generated = 0
    if not errors and not creation_errors:
        if finalize_run:
            generated = retention.release_run(run_id)
            retention.finish(run_id)
        for scope_id in completed_scopes:
            store.complete(scope_id)
    # Immediate temporary-file cleanup; other categories keep their deadlines.
    temporary = retention.sweep(owner_id=run_id, categories=['runtime_tmp']) if finalize_run else {'queued': 0}
    outcomes = retention.queue.run_pending() if temporary['queued'] or released or generated else []
    return {'status': 'error' if errors else ('incomplete' if creation_errors else 'complete'),
            'resources': released, 'errors': errors + creation_errors,
            'files': outcomes, **({'wall_unregister_receipts': wall_receipts} if wall_receipts else {})}
