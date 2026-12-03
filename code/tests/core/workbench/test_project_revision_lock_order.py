"""Workbench page saves and the Project/directory owners serialize at the same queue."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Event, local
from time import monotonic, sleep

import pytest

from management_common.directory.cleanup_store import DirectoryCleanupStore
from management_common.directory.move_store import DirectoryMoveStore
from management_common.portal.database import portal_database
from management_portal.resources.project_rename import ProjectRename, Rewriter
from management_portal.society_service.directory_relocation import rewrite_project_database
from management_portal.workbench.store import Store
from tests.support.registry_support import write_projects


@pytest.mark.parametrize('domain', ['move', 'delete', 'id'])
@pytest.mark.parametrize('first', ['domain', 'save'])
def test_queue_serializes_page_commit(domain, first, monkeypatch, tmp_path):
    root = tmp_path / 'Old'
    root.mkdir()
    target = root.with_name('New') if domain == 'move' else root
    write_projects({'projects': [{'id': 'Old', 'path': str(root)}]})
    store = Store()
    page = {'title': 'page', 'html': '<p>Old</p>', 'project_ids': ['Old']}
    app = store.create('workbench_010101010101', page, 'alice')['workbench_id']
    store.publish(app, 'alice', 1)
    if domain == 'delete':
        # Even independent pages used to contend on the schema-wide lock.
        victim = store.create('workbench_020202020202', page, 'alice')['workbench_id']

    db = portal_database(schema='society')
    change = ProjectRename('Old', 'New', root, target)
    def rename():
        return rewrite_project_database(change, Rewriter(change), apply=True)

    mover = DirectoryMoveStore()
    stage = local()
    ready, allow_domain, holding, attempting, release = (Event() for _ in range(5))
    pids = {}
    def enter_domain():
        ready.set()
        assert allow_domain.wait(10)
        stage.role = 'domain'

    # Let the real journal prepare the directory before either commit starts.
    commit = mover._commit
    def moving_commit(*args, **kwargs):
        enter_domain()
        return commit(*args, **kwargs)
    monkeypatch.setattr(mover, '_commit', moving_commit)

    def domain_work():
        if domain == 'move':
            return mover.move(root, target, owner_id='New', actor='alice', terminate=lambda *_: None,
                              database=db, update=lambda *_: rename(), dependencies=lambda *_: None)
        enter_domain()
        if domain == 'delete':
            return store.delete(victim, 'alice')
        return rename()

    def save():
        stage.role = 'save'
        return store.update(app, {'title': 'Saved'}, 'alice', 1)

    lock = DirectoryCleanupStore.lock
    def observe_lock(queue, connection):
        role = getattr(stage, 'role', None)
        if role is None or role in pids:
            return lock(queue, connection)
        pids[role] = connection.execute('SELECT pg_backend_pid()').fetchone()[0]
        if role == first:
            lock(queue, connection)
            holding.set()
            assert release.wait(10)
        else:
            attempting.set()
            lock(queue, connection)
    monkeypatch.setattr(DirectoryCleanupStore, 'lock', observe_lock)
    second = 'save' if first == 'domain' else 'domain'
    with ThreadPoolExecutor(max_workers=2) as pool:
        domain_future = pool.submit(copy_context().run, domain_work)
        try:
            assert ready.wait(10)
            if first == 'domain':
                allow_domain.set()
                assert holding.wait(10)
            save_future = pool.submit(copy_context().run, save)
            assert holding.wait(10)
            allow_domain.set()
            assert attempting.wait(10)
            with db.read() as monitor:
                deadline = monotonic() + 5
                while True:
                    blockers = monitor.execute('SELECT pg_blocking_pids(%s)', (pids[second],)).fetchone()[0]
                    if pids[first] in blockers:
                        break
                    assert monotonic() < deadline, (pids, blockers)
                    sleep(0.01)
            print(f'{domain} {first}-first: PostgreSQL waiter={pids[second]} blocker={pids[first]}')
        finally:
            allow_domain.set()
            release.set()
        domain_future.result(timeout=15)
        save_future.result(timeout=15)

    current = store.get(app, 'alice')
    assert current['title'] == 'Saved' and current['revision'] == 2
    assert current['project_ids'] == (['Old'] if domain == 'delete' else ['New'])
    if domain == 'move':
        assert target.is_dir() and not root.exists()
    if domain == 'delete':
        assert all(item['workbench_id'] != victim for item in store.list('alice'))
