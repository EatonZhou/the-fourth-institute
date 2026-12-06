"""Current domain identities, store startup and commit boundaries.

:module: platform.core
"""
from tests.support.runtime_configuration_support import configure_runtime
from management_common.runtime_configuration import configuration
from pathlib import Path
from management_common.portal.database import portal_database_url

import psycopg
import pytest
from psycopg import sql







@pytest.mark.parametrize('collection', ['resident', 'lineage', 'workbench'])
def test_deleted_identity_guard_rejects_reuse_and_inheritance(collection):
    """删除身份拒绝复用及被继承且允许保留删除记录"""
    from management_portal.resources.registry_store import RegistryStore
    from management_portal.resources.deleted_identity_boundary import require_live_identity

    registry = RegistryStore()
    from management_common.state import deletions
    from management_portal.workbench.store import Store

    deleted_id = collection + '_111111111111'
    live_id = collection + '_222222222222'
    with registry.database.transaction() as connection:
        deletions.record(connection, collection, deleted_id, cause='test-delete', deleted_by='alice')
    def create(identity):
        if collection == 'workbench':
            return Store().create(identity, {'title': 'Live', 'html': '<p>Page</p>',
                                             'project_ids': []}, 'alice')
        with registry.writer(collection) as writer:
            writer.put(collection, identity, {'resource_id': identity, 'title': 'Live'})

    with pytest.raises(PermissionError, match='deleted identity'):
        create(deleted_id)
    with pytest.raises(PermissionError, match='deleted identity'):
        registry.database.write(lambda connection: require_live_identity(
            connection, live_id, parents=[deleted_id]))
    create(live_id)
    with registry.database.readonly_snapshot() as conn:
        assert deletions.get(conn, collection, deleted_id)['cause'] == 'test-delete'
        assert deletions.get(conn, collection, live_id) is None
    live = Store().get(live_id, 'alice') if collection == 'workbench' else registry.get(collection, live_id)
    assert live['title'] == 'Live'


def test_existing_store_starts_without_waiting_for_its_table_locks():
    """表和索引都已存在时，存储启动不再执行建索引语句，不必等别的事务释放表锁"""
    import threading
    from management_portal.resources.workspace.store import WorkspaceStore as start
    table = 'workspaces'
    schema = start().database.schema
    with psycopg.connect(portal_database_url()) as holder:
        # Any open write on the table blocks a startup DDL statement.
        holder.execute(sql.SQL('LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE').format(sql.Identifier(schema, table)))
        starting = threading.Thread(target=start, daemon=True)
        starting.start()
        starting.join(5)
        waited = starting.is_alive()
        holder.rollback()
    starting.join(30)
    assert not waited


def test_search_identity_notifications_observe_commit_and_skip_rollback(monkeypatch):
    """检索身份通知提交后可见且回滚时不发送"""
    import pytest
    from management_portal.resources import semantic_search_store as store

    seen = []
    def notify(identifiers):
        # Independent index readers must see the committed search, even when
        # the surface lock was nested inside an identity-wide transaction.
        with psycopg.connect(portal_database_url()) as connection:
            rows = connection.execute(sql.SQL('SELECT search_id FROM {}').format(
                sql.Identifier(configuration().database_namespace + '_semantic_search', 'jobs'))).fetchall()
        seen.append((set(identifiers), {row[0] for row in rows}))

    monkeypatch.setattr(store, '_notify', notify)
    with store.identity_lock():
        with store.PAPER_SEARCHES.locked():
            store.PAPER_SEARCHES.write([{'search_id': 'search_111111111111'}])
        assert seen == []
    assert seen == [({'search_111111111111'}, {'search_111111111111'})]
    committed = store.PAPER_SEARCHES.load()
    assert [(row['search_id'], row['surface'], row['status']) for row in committed] == [
        ('search_111111111111', 'paper', 'queued'),
    ]
    with pytest.raises(ValueError):
        with store.identity_lock():
            with store.PAPER_SEARCHES.locked():
                store.PAPER_SEARCHES.write([{'search_id': 'search_222222222222'}])
            raise ValueError('cancel identity update')
    assert len(seen) == 1
    assert store.PAPER_SEARCHES.load() == committed
