"""Interrupted creations remain owned until the reviewed owner cleanup finishes.

:module: resource.service
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext

import psycopg
import pytest

from management_common.directory.cleanup_store import get_directory_cleanup_store
from management_portal.permission_system.access import identity_store
from management_portal.permission_system.access.portal_access_control import PortalAccessStore
from management_portal.resources.creation import Creation
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.directory.registrations import register_owned
from management_portal.society_service.creation_intents import CreationIntent
from tests.support.experiment_resource_provider_test_support import experiment_service
from tests.support.workspace_redirected_retirement_test_support import workspace, resource_workspace, prepare


def test_registration_paths_serialize_overlaps_and_allow_unrelated_registration(workspace):
    prepare(workspace)
    registry = get_registry_store()
    queue = get_directory_cleanup_store()
    left = workspace.root / 'site'
    right = workspace.root / 'other'
    left.mkdir()
    right.mkdir()
    def check(path):
        with queue.database.transaction() as conn:
            conn.execute("SET LOCAL lock_timeout='250ms'")
            queue.lock_registration_paths(conn, [path])
    def legacy_check():
        with queue.database.transaction() as conn:
            conn.execute("SET LOCAL lock_timeout='250ms'")
            queue.lock(conn)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with registry.writer('knowledge', registration_paths=[left]) as writer:
            worker.submit(check, right).result(timeout=5)
            worker.submit(register_owned, 'paper', 'paper_bbbbbbbbbbbb', [right]).result(timeout=5)
            for conflict in (left / 'child', left.parent, left.with_name('SITE')):
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    worker.submit(check, conflict).result(timeout=5)
            with pytest.raises(psycopg.errors.LockNotAvailable):
                worker.submit(legacy_check).result(timeout=5)
            with pytest.raises(ValueError, match='outside locked registration'):
                queue.assert_available(right, connection=writer.connection, registration_paths=writer.registration_paths)
        worker.submit(legacy_check).result(timeout=5)


def test_account_revision_is_committed_with_access_change(isolated_portal_case):
    identity_store.install()
    writer, reader = PortalAccessStore(), PortalAccessStore()
    writer.upsert_user('version-reader', actor='portal', status='active')
    assert reader.user('version-reader')['status'] == 'active'
    revision = reader.state.revision()
    with pytest.raises(RuntimeError, match='rollback'):
        with writer.state.transaction() as conn:
            conn.execute("UPDATE user_accounts SET status='disabled' WHERE username='version-reader'")
            assert reader.user('version-reader')['status'] == 'disabled'
            raise RuntimeError('rollback')
    assert revision == reader.state.revision()
    assert reader.user('version-reader')['status'] == 'active'
    with writer.state.transaction() as conn:
        conn.execute("UPDATE user_accounts SET status='disabled' WHERE username='version-reader'")
    assert reader.state.revision() > revision
    assert reader.user('version-reader')['status'] == 'disabled'


def test_failed_registration_keeps_same_id_and_clears_failure_on_success(experiment_service, monkeypatch):
    from management_portal.resources.providers import experiment
    service, _ = experiment_service
    payload = {'project_id':'OSForAgent', 'title':'Retry', 'slug':'retry'}
    actor, operation = 'resident_aaaaaaaaaaaa', 'retry-registration'
    def fail(*args, **kwargs):
        raise ValueError('provider rejected fixture')
    with monkeypatch.context() as patch:
        patch.setattr(experiment, 'register_experiment', fail)
        with pytest.raises(ValueError, match='provider rejected fixture'):
            service.register('experiment', payload, actor=actor, operation_id=operation)
    ledger = service._registrations
    rid = ledger.existing('experiment', payload, actor=actor, operation_id=operation)
    def outcome():
        with ledger._database.read() as conn:
            row = ledger._find(conn, ledger._key(actor, operation))
            return row['state'], row['last_error']
    assert outcome() == ('queued', 'provider/ValueError')
    assert service.register('experiment', payload, actor=actor, operation_id=operation)['resource_id'] == rid
    ledger.record_failure(rid, 'late concurrent failure')
    assert outcome() == ('succeeded', '')


def test_permission_path_cache_reloads_after_commit_not_rollback(isolated_portal_case, monkeypatch, record_property):
    from management_portal.permission_system.engine.store import Store
    store = Store()
    store.install()
    with store.transaction() as conn:
        store.place(conn, 'R', 'test-path', ['parent-a'])
    calls = []
    read = store._read_snapshot

    def observe(*args):
        calls.append(None)
        return read(*args)
    monkeypatch.setattr(store, '_read_snapshot', observe)
    def path():
        return store.snapshot('alice', ['test-path'], active=True).resources['test-path']
    assert path() == path() == ['parent-a', 'test-path']
    assert len(calls) == 1
    with ThreadPoolExecutor(max_workers=1) as other:
        with pytest.raises(RuntimeError, match='rollback'):
            with store.transaction() as conn:
                store.place(conn, 'R', 'test-path', ['parent-b'])
                assert path() == ['parent-b', 'test-path']
                assert other.submit(path).result(timeout=5) == ['parent-a', 'test-path']
                raise RuntimeError('rollback')
        assert path() == ['parent-a', 'test-path']
        grant_version = store.version()
        with store.transaction() as conn:
            store.place(conn, 'R', 'test-path', ['parent-c'])
        assert store.version() == grant_version
        assert other.submit(path).result(timeout=5) == ['parent-c', 'test-path']
        assert path() == ['parent-c', 'test-path']
    assert len(calls) == 3
    record_property('full_path_queries', len(calls))


@pytest.mark.parametrize('failure', ['rolled_back', 'expired', 'ack_lost'])
def test_fork_owner_and_directory_deadline(workspace, failure):
    from management_portal.society_service.creation_intents import check_creation_deadline, expire_creation_deadline
    prepare(workspace)
    rid = 'resident_00112233aabb'
    actor = 'fixture-owner'
    root = workspace.root / 'fork'
    intent = CreationIntent('create_resident_context_fork', actor, {'owner': actor}, operation_id=failure)
    snapshot = {'resident_id': rid, 'record': {'resident_id': rid, 'created_by': actor}}
    creation = Creation(rid, actor=actor, payload=intent.request, operation_id=intent.key)
    with pytest.raises(RuntimeError) if failure != 'expired' else nullcontext():
        with intent.open(lambda: snapshot):
            with creation.prepare([(root, 'directory')]):
                creation.publish(lambda _, stage: (stage / 'resident.md').write_text('fixture'))
                if failure != 'expired':
                    with creation.db.transaction() as conn, creation.registration(conn):
                        intent.complete(conn)
                        if failure == 'rolled_back':
                            raise RuntimeError('owner rollback')
                    raise RuntimeError('committed acknowledgement lost')
    if failure == 'expired':
        assert root.exists() and check_creation_deadline(intent.key, {}) > 0
    for _ in range(2):
        expire_creation_deadline(intent.key, {}, 'deadline')
    assert check_creation_deadline(intent.key, {}) is None
    assert root.exists() == (failure == 'ack_lost')
    intent.refresh()
    if failure == 'ack_lost':
        assert intent.snapshot['completed'] and 'cancellation' not in intent.snapshot
    else:
        assert intent.snapshot['cancellation']
        with creation.db.read() as conn:
            row = conn.execute('SELECT completed,aborted,cleanup_complete FROM resource_creations '
                               'WHERE operation_id=%s', (creation.key,)).fetchone()
            assert tuple(row) == (False, True, True)
            assert not conn.execute('SELECT 1 FROM path_reservations WHERE operation_id=%s',
                                    (creation.key,)).fetchone()


def test_reviewed_reservation_deadline_rechecks_and_keeps_identity(workspace):
    from management_portal.resources.lifecycle_tasks import REGISTRATION, expire_registration
    from management_portal.resources.registration import ResourceRegistrationStore
    prepare(workspace)
    ledger = ResourceRegistrationStore()
    key = 'reviewed-reservation'
    rid = 'plan_0123456789af'
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    payload = {"title":"original"}
    ledger.reserve("plan",payload,actor="alice",operation_id=key,allocate=lambda:rid)
    with pytest.raises(ValueError, match="different arguments"):
        ledger.reserve("plan",{"title":"changed"},actor="alice",operation_id=key,allocate=lambda:pytest.fail())
    task_id = ledger._key("alice",key)
    with ledger._database.transaction() as conn:
        conn.execute(f"UPDATE {store.schema()}.tasks SET deadline_at=now(),next_attempt_at=now() WHERE kind=%s AND task_id=%s",
                     (REGISTRATION,task_id))
    with pytest.raises(ValueError, match="deadline"):
        ledger.existing("plan",payload,actor="alice",operation_id=key)
    with ledger._database.transaction() as conn:
        job = store.claim_one(conn,"resource-owner",REGISTRATION,task_id,owner_service="ResourceService",
                              lease_seconds=90,expired=True)
    with attempt_scope(job):
        expire_registration(task_id,job["payload"],"expired")
        expire_registration(task_id,job["payload"],"expired")
    with ledger._database.read() as conn:
        row = ledger._find(conn,task_id)
        assert row["state"] == "failed" and row["subject"] == rid
        assert row["payload"]["fingerprint"] == ledger._fingerprint("plan",payload,actor="alice")
    with pytest.raises(ValueError, match="expired|review"):
        ledger.existing("plan",payload,actor="alice",operation_id=key)


def test_expired_creation_waits_for_writer_then_releases_its_claim(workspace):
    from management_portal.resources.lifecycle_tasks import check_creation, expire_creation
    prepare(workspace)
    root = workspace.root / 'expired'
    creation = Creation('experiment_eeeeeeeeeeee', actor='alice', payload={}, operation_id='expired')
    with creation.prepare([(root, 'directory')]):
        creation.publish(lambda _, stage: (stage / 'owned').write_text('proof'))
        assert check_creation(creation.key, {}) > 0
        with pytest.raises(RuntimeError, match='ownership is active'):
            expire_creation(creation.key, {}, 'deadline')
        assert root.is_dir()
    expire_creation(creation.key, {}, 'deadline')
    expire_creation(creation.key, {}, 'deadline')
    assert not root.exists() and check_creation(creation.key, {}) is None


def test_lineage_expiry_and_review_hold_keep_unrelated_files(workspace):
    from management_portal.society_service.creation_intents import expire_creation_deadline
    prepare(workspace)
    rid = 'lineage_321123321123'
    root = workspace.root / 'pending-lineage'
    intent = CreationIntent('lineage', 'alice', {}, operation_id='fixture')
    with intent.open(lambda: {'lineage_id': rid, 'lineage': {'lineage_id': rid}}):
        creation = Creation(rid, actor='alice', operation_id=intent.key, payload={})
        with creation.prepare([(root, 'directory')]):
            creation.publish(lambda _, stage: (stage / 'file').write_text('original'))
    root.rename(root.with_name('moved'))
    root.mkdir()
    (root / 'file').write_text('replacement')
    expire_creation_deadline(intent.key, {}, 'deadline')
    intent.refresh()
    assert intent.snapshot['expiry_review'] and (root / 'file').read_text() == 'replacement'


def test_owners_discover_resource_and_fork_deadlines(monkeypatch):
    from management_common.tasks import runtime

    handlers = {}
    monkeypatch.setattr(runtime, '_HANDLERS', {})
    monkeypatch.setattr(runtime, '_SCANNERS', {})
    monkeypatch.setattr(runtime.Scanner, 'start', lambda scanner: handlers.update({scanner.owner_service: scanner.handlers}))
    monkeypatch.setattr(runtime.Scanner, 'stop', lambda scanner: None)
    expected = {
        'ResourceService': {'resource-registration', 'resource-creation', 'resource-file-change'},
        'SocietyService': {'resource-fork-creation', 'resource-lineage-creation'},
    }
    for owner, kinds in expected.items():
        runtime.service_lifespan(owner)()
        assert kinds <= handlers[owner].keys()
        assert all(callable(callback) for kind in kinds for callback in handlers[owner][kind])
    assert handlers['SocietyService'].keys().isdisjoint(handlers['ResourceService'])
