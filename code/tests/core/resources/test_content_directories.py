"""Paper and Knowledge directory ownership, revisions and historical imports."""
import pytest

from management_portal.resources import content_directories as owner
from management_portal.resources.registry_store import get_registry_store
from tests.support.directory_fixture_support import directory_owners  # noqa: F401

pytestmark = pytest.mark.isolated_storage_shape


def saved(store):
    with store.database.readonly_snapshot() as connection:
        return [tuple(row) for row in connection.execute(
            "SELECT collection, document_id, revision, document_json, xmin::text "
            "FROM content_directory_records ORDER BY collection, document_id")]


def test_shapes_batch_revision_noop_rollback_and_delete(directory_owners):
    store = get_registry_store()
    inputs = [{}, {'id': None}, {'directories': []}, {'directory': None},
              {'id': 'opaque', 'directories': [], 'directory': ''}]
    expected = {str(index): doc for index, doc in enumerate(inputs)}
    with store.writer(*owner.KINDS) as writer:
        for collection in owner.KINDS:
            for key, doc in expected.items():
                writer.put(collection, key, doc)
    before = saved(store)
    revisions = store.revisions(owner.KINDS)
    assert len({row[2] for row in before if row[0] == 'paper'}) == 1
    assert store.readonly_snapshot('paper')[1] == expected
    with store.writer(*owner.KINDS) as writer:
        for collection, key, _, doc, _ in before:
            writer.put(collection, key, doc)
    assert before == saved(store) and revisions == store.revisions(owner.KINDS)

    with pytest.raises(RuntimeError, match='rollback'), store.writer(*owner.KINDS) as writer:
        writer.delete('paper', '0')
        writer.put('knowledge', '0', {'id': 'changed'})
        raise RuntimeError('rollback')
    assert before == saved(store)
    with store.writer('paper') as writer:
        assert writer.delete('paper', '0')
    assert store.get('paper', '0') is None
    with store.writer('paper') as writer:
        writer.put('paper', '0', inputs[0])
    assert store.get('paper', '0') == {}


def test_installed_knowledge_primary_preserves_registration_and_paper_shape(directory_owners):
    store = get_registry_store()
    with store.writer('knowledge') as writer:
        writer.put('knowledge', 'installed', {'directories': []})
    document = {'directories': [], 'primary_file': 'notes.md'}
    owner.validate({'directories': []})
    with pytest.raises(ValueError):
        owner.validate(document)
    with store.writer('knowledge') as writer:
        writer.put('knowledge', 'installed', document)
    assert store.readonly_snapshot('knowledge')[1]['installed'] == document
    with pytest.raises(ValueError), store.writer('paper') as writer:
        writer.put('paper', 'wrong-owner', document)
    with pytest.raises(ValueError), store.writer('knowledge') as writer:
        writer.put('knowledge', 'invalid', {'primary_file': ['notes.md']})


def test_offline_shape_change_checks_and_preserves_existing_rows(directory_owners):
    from scripts.migrate_content_directory_shape import migrate
    store = get_registry_store()
    with store.writer('knowledge') as writer:
        writer.put('knowledge', 'historical', {'directories': []})
    before = saved(store)
    with store.database.transaction() as conn:
        conn.execute("""ALTER TABLE content_directory_records DROP CONSTRAINT content_directory_shape,
            ADD CONSTRAINT content_directory_records_document_json_check1
            CHECK(document_json - ARRAY['id','directories','directory']::text[] = '{}'::jsonb)""")
    with store.database.readonly_snapshot() as conn:
        assert migrate(conn, store.database.schema, apply=False)['pending']
    with store.database.transaction() as conn:
        assert not migrate(conn, store.database.schema, apply=True)['pending']
        assert not migrate(conn, store.database.schema, apply=True)['pending']
    assert saved(store) == before
