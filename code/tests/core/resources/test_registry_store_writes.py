"""Registry write semantics against the isolated PostgreSQL session fixture."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from management_common.directory import dependencies
from management_portal.resources.registry_store import RegistryStore
from tests.support.directory_fixture_support import directory_owners  # noqa: F401


@pytest.fixture
def registry():
    return RegistryStore()


def rows(registry, collection):
    with registry.database.read() as db:
        return [dict(row) for row in db.execute(
            'SELECT document_id, document_json, revision, xmin::text, ctid::text '
            'FROM registry_documents WHERE collection=%s ORDER BY document_id',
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
    with registry.writer('sample') as writer:
        writer.put('sample', 'one', original)
    before = rows(registry, 'sample')
    revision = registry.revision('sample')
    state = revision_state(registry, 'sample')
    for _ in range(3):
        with registry.writer('sample') as writer:
            writer.put('sample', 'one', equivalent)
        assert writer.committed
        assert writer.revisions == {'sample': revision}
        assert writer.advances('sample', revision) is None
    assert rows(registry, 'sample') == before
    assert revision_state(registry, 'sample') == state
    assert registry.changes_since('sample', revision) == (revision, {}, 1)
    record_property('repeat_writes', 3)
    record_property('document_and_collection_tuple_versions_unchanged', True)
    record_property('sequence_unchanged', True)


@pytest.mark.parametrize('before,after', [
    ({'value': True}, {'value': 1}),
    ({'value': [1, 2]}, {'value': [2, 1]}),
    ({}, {'value': None}),
])
def test_distinct_json_advances_revision_and_cache(registry, before, after):
    with registry.writer('sample') as writer:
        writer.put('sample', 'one', before)
    old = rows(registry, 'sample')
    revision = registry.revision('sample')
    with registry.writer('sample') as writer:
        writer.put('sample', 'one', after)
    new_revision = registry.revision('sample')
    assert new_revision > revision
    assert writer.advances('sample', revision) == new_revision
    assert writer.advances('sample', revision - 1) is None
    assert rows(registry, 'sample')[0]['ctid'] != old[0]['ctid']
    assert registry.changes_since('sample', revision) == (new_revision, {'one': after}, 1)


def test_mixed_batch_changes_only_affected_documents(registry):
    with registry.writer('sample') as writer:
        writer.put('sample', 'changed', {'value': 1})
        writer.put('sample', 'stable', {'value': 2})
    stable = rows(registry, 'sample')[1]
    previous = registry.revision('sample')
    with registry.writer('sample') as writer:
        writer.put('sample', 'stable', {'value': 2})
        assert writer.revisions == {'sample': previous}
        writer.put('sample', 'changed', {'value': 3})
        changed = rows(registry, 'sample')[0]
        writer.put('sample', 'changed', {'value': 3})
        assert rows(registry, 'sample')[0] == changed
        writer.put('sample', 'stable', {'value': 2})
        writer.put('sample', 'new', {})
    assert rows(registry, 'sample')[2] == stable
    revision, changes, count = registry.changes_since('sample', previous)
    assert changes == {'changed': {'value': 3}, 'new': {}}
    assert count == 3
    assert writer.revisions == {'sample': revision}


def test_borrowed_transaction_rollback_keeps_documents_and_cache(registry):
    with registry.writer('sample') as writer:
        writer.put('sample', 'one', {'value': 1})
    before = rows(registry, 'sample')
    previous = registry.revision('sample')
    with pytest.raises(RuntimeError, match='rollback'):
        with registry.database.transaction() as connection:
            with registry.writer('sample', connection=connection) as writer:
                writer.put('sample', 'one', {'value': 1})
                writer.put('sample', 'one', {'value': 2})
            assert not writer.committed
            assert writer.advances('sample', previous) is None
            abandoned = writer.revisions['sample']
            raise RuntimeError('rollback')
    assert rows(registry, 'sample') == before
    assert registry.revision('sample') == previous
    with registry.writer('sample') as writer:
        writer.put('sample', 'one', {'value': 2})
    assert writer.revisions['sample'] > abandoned


def test_equal_document_still_checks_deleted_identity_and_collection_lock(registry):
    rid = 'resident_123456789abc'
    document = {'status': 'active', 'resource_id': rid}
    with registry.writer('resident') as writer:
        writer.put('resident', rid, document)
    before = rows(registry, 'resident')
    registry.database.write(lambda db: db.execute(
        'INSERT INTO deleted_identities(resource_id) VALUES (%s)', (rid,),
    ))
    state = revision_state(registry, 'resident')
    with pytest.raises(PermissionError, match='deleted identity'):
        with registry.writer('resident') as writer:
            writer.put('resident', rid, document)
    with pytest.raises(ValueError, match='not locked'):
        with registry.writer('sample') as writer:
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
        with registry.writer('sample') as writer:
            writer.put('sample', 'one', {'value': 1})
            persisted = rows(registry, 'sample')
        return writer.revisions, persisted

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(put) for _ in range(2)]
        results = [future.result(timeout=15) for future in pending]
    assert results[0] == results[1]
    assert registry.revision('sample') == expected
    assert registry.snapshot('sample') == (registry.revision('sample'), {'one': {'value': 1}})
    assert results[0][0] == {'sample': expected}


def test_project_cache_accepts_a_put_equal_after_storage_normalization(registry):
    from management_portal.resources import project_registry

    project_registry.reset_cache_for_tests()
    project_registry.replace({**project_registry.empty_registry(), 'projects': [{
        'id': 'Example', 'directory': {'owner_id': 'Example'}, 'description': 'same �',
    }]})
    before = revision_state(registry, project_registry.COLLECTION)
    with project_registry.mutate() as payload:
        payload['projects'][0]['description'] = 'same \x00'
    assert revision_state(registry, project_registry.COLLECTION) == before
    project_registry.reset_cache_for_tests()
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
