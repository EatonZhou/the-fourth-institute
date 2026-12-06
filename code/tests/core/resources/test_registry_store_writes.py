"""Registry write semantics against the isolated PostgreSQL session fixture."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from psycopg import sql

from management_common.directory import dependencies
from management_portal.resources.registry_store import RegistryStore, collection_table
from tests.support.directory_fixture_support import directory_owners  # noqa: F401


@pytest.fixture
def registry():
    return RegistryStore()


def rows(registry, collection):
    with registry.database.read() as db:
        return [dict(row) for row in db.execute(
            sql.SQL('SELECT document_id, document_json, revision, xmin::text, ctid::text '
                    'FROM {} WHERE collection=%s ORDER BY document_id').format(sql.Identifier(collection_table(collection))),
            (collection,),
        ).fetchall()]


def revision_state(registry, collection):
    with registry.database.read() as db:
        current = db.execute(
            'SELECT revision, xmin::text, ctid::text FROM registry_collections WHERE collection=%s',
            (collection,),
        ).fetchone()
        sequence = db.execute('SELECT last_value, is_called FROM registry_revision_seq').fetchone()
    return dict(current), dict(sequence)


def test_equal_json_keeps_rows_sequence_and_incremental_cache_unchanged(registry, record_property):
    original = {'nested': {'b': None, 'a': [1, '中文']}, 'number': 1}
    equivalent = {'number': 1.0, 'nested': {'a': (1.0, '中文'), 'b': None}}
    with registry.writer('aibackend') as writer:
        writer.put('aibackend', 'one', original)
    before = rows(registry, 'aibackend')
    revision = registry.revision('aibackend')
    state = revision_state(registry, 'aibackend')
    for _ in range(3):
        with registry.writer('aibackend') as writer:
            writer.put('aibackend', 'one', equivalent)
        assert writer.committed
        assert writer.revisions == {'aibackend': revision}
        assert writer.advances('aibackend', revision) is None
    assert rows(registry, 'aibackend') == before
    assert revision_state(registry, 'aibackend') == state
    assert registry.changes_since('aibackend', revision) == (revision, {}, 1)
    record_property('repeat_writes', 3)
    record_property('document_and_collection_tuple_versions_unchanged', True)
    record_property('sequence_unchanged', True)


@pytest.mark.parametrize('before,after', [
    ({'value': True}, {'value': 1}),
    ({'value': [1, 2]}, {'value': [2, 1]}),
    ({}, {'value': None}),
])
def test_distinct_json_advances_revision_and_cache(registry, before, after):
    with registry.writer('aibackend') as writer:
        writer.put('aibackend', 'one', before)
    old = rows(registry, 'aibackend')
    revision = registry.revision('aibackend')
    with registry.writer('aibackend') as writer:
        writer.put('aibackend', 'one', after)
    new_revision = registry.revision('aibackend')
    assert new_revision > revision
    assert writer.advances('aibackend', revision) == new_revision
    assert writer.advances('aibackend', revision - 1) is None
    assert rows(registry, 'aibackend')[0]['ctid'] != old[0]['ctid']
    assert registry.changes_since('aibackend', revision) == (new_revision, {'one': after}, 1)


def test_mixed_batch_changes_only_affected_documents(registry):
    with registry.writer('aibackend') as writer:
        writer.put('aibackend', 'changed', {'value': 1})
        writer.put('aibackend', 'stable', {'value': 2})
    stable = rows(registry, 'aibackend')[1]
    previous = registry.revision('aibackend')
    with registry.writer('aibackend') as writer:
        writer.put('aibackend', 'stable', {'value': 2})
        assert writer.revisions == {'aibackend': previous}
        writer.put('aibackend', 'changed', {'value': 3})
        changed = rows(registry, 'aibackend')[0]
        writer.put('aibackend', 'changed', {'value': 3})
        assert rows(registry, 'aibackend')[0] == changed
        writer.put('aibackend', 'stable', {'value': 2})
        writer.put('aibackend', 'new', {})
    assert rows(registry, 'aibackend')[2] == stable
    revision, changes, count = registry.changes_since('aibackend', previous)
    assert changes == {'changed': {'value': 3}, 'new': {}}
    assert count == 3
    assert writer.revisions == {'aibackend': revision}


def test_borrowed_transaction_rollback_keeps_documents_and_cache(registry):
    with registry.writer('aibackend') as writer:
        writer.put('aibackend', 'one', {'value': 1})
    before = rows(registry, 'aibackend')
    previous = registry.revision('aibackend')
    with pytest.raises(RuntimeError, match='rollback'):
        with registry.database.transaction() as connection:
            with registry.writer('aibackend', connection=connection) as writer:
                writer.put('aibackend', 'one', {'value': 1})
                writer.put('aibackend', 'one', {'value': 2})
            assert not writer.committed
            assert writer.advances('aibackend', previous) is None
            abandoned = writer.revisions['aibackend']
            raise RuntimeError('rollback')
    assert rows(registry, 'aibackend') == before
    assert registry.revision('aibackend') == previous
    with registry.writer('aibackend') as writer:
        writer.put('aibackend', 'one', {'value': 2})
    assert writer.revisions['aibackend'] > abandoned


def test_equal_document_still_checks_deleted_identity_and_collection_lock(registry):
    rid = 'resident_123456789abc'
    document = {'resource_id': rid}
    with registry.writer('resident') as writer:
        writer.put('resident', rid, document)
    before = rows(registry, 'resident')
    registry.database.write(lambda db: db.execute(
        "INSERT INTO deleted_identities(kind,resource_id,cause) VALUES ('resident',%s,'test')", (rid,),
    ))
    state = revision_state(registry, 'resident')
    with pytest.raises(PermissionError, match='deleted identity'):
        with registry.writer('resident') as writer:
            writer.put('resident', rid, document)
    with pytest.raises(ValueError, match='not locked'):
        with registry.writer('aibackend') as writer:
            writer.put('resident', rid, document)
    assert rows(registry, 'resident') == before
    assert revision_state(registry, 'resident') == state


def test_concurrent_identical_inserts_allocate_one_revision(registry):
    ready = Barrier(2)
    with registry.database.read() as db:
        sequence = db.execute('SELECT last_value, is_called FROM registry_revision_seq').fetchone()
    expected = int(sequence['last_value']) + int(sequence['is_called'])

    def put():
        ready.wait(timeout=10)
        with registry.writer('aibackend') as writer:
            writer.put('aibackend', 'one', {'value': 1})
            persisted = rows(registry, 'aibackend')
        return writer.revisions, persisted

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(put) for _ in range(2)]
        results = [future.result(timeout=15) for future in pending]
    assert results[0] == results[1]
    assert registry.revision('aibackend') == expected
    assert registry.snapshot('aibackend') == (registry.revision('aibackend'), {'one': {'value': 1}})
    assert results[0][0] == {'aibackend': expected}


def test_project_cache_accepts_a_put_equal_after_storage_normalization(registry):
    from management_portal.resources import project_registry

    project_registry.clear_cache()
    project_registry.replace({**project_registry.empty_registry(), 'projects': [{
        'id': 'Example', 'directory': {'owner_id': 'Example'}, 'description': 'same �',
    }]})
    before = revision_state(registry, project_registry.COLLECTION)
    with project_registry.mutate() as payload:
        payload['projects'][0]['description'] = 'same \x00'
    assert revision_state(registry, project_registry.COLLECTION) == before
    project_registry.clear_cache()
    assert project_registry.load()['projects'][0]['description'] == 'same �'


def test_directory_mirror_changes_atomically_and_skips_repeated_values(registry, directory_owners, tmp_path):
    rid = 'repo_123456789abc'
    original = {'id': rid, 'canonical_checkout': str(tmp_path / 'first')}
    changed = {'id': rid, 'canonical_checkout': str(tmp_path / 'second')}

    def mirror():
        with registry.database.read() as db:
            return [dict(row) for row in db.execute(
                f'SELECT *, xmin::text, ctid::text FROM {dependencies.schema()}.directory_dependencies '
                "WHERE kind='resource' AND object_id=%s ORDER BY slot", ('repo:' + rid,),
            ).fetchall()]

    with registry.writer('repo') as writer:
        writer.put('repo', rid, original)
    before = mirror()
    assert len(before) == 1
    with registry.writer('repo') as writer:
        writer.put('repo', rid, original)
    assert mirror() == before
    with pytest.raises(RuntimeError, match='rollback'):
        with registry.writer('repo') as writer:
            writer.put('repo', rid, changed)
            assert mirror() != before
            raise RuntimeError('rollback')
    assert mirror() == before
    assert registry.get('repo', rid) == original
    with registry.writer('repo') as writer:
        writer.put('repo', rid, changed)
    assert mirror()[0]['location'] == dependencies.cleanup_location(tmp_path / 'second')
    with registry.writer('repo') as writer:
        assert writer.delete('repo', rid)
    assert mirror() == []
