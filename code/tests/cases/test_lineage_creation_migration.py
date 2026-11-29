import pytest

from scripts import migrate_lineage_creation as migration
from management_portal.society_service.lineage_state import _sync_lineage_resource_identity
from management_portal.society_service.resource_client import sync_lineage
from tests.cases.test_domain_tombstone_and_restore import projection  # noqa: F401
from tests.cases.test_resident_folder_creation_contract import future_creation_store  # noqa: F401


def test_repair_previews_and_applies_once(future_creation_store, monkeypatch):
    from management_portal.society_service import resident_domain, resident_catalog
    from management_portal.society_service import lineage_storage

    # Exercise the real Project path. This fixture usually redirects it into the personal area.
    monkeypatch.setattr(lineage_storage, 'lineage_folder_for_project', migration.lineage_folder_for_project)

    resident = resident_domain.register_resident({'title': 'Original', 'project_id': 'project_test'}, 'sample_admin')
    lid = resident['lineage_id']
    db = resident_catalog.get_catalog().state_store.database
    folder = migration.lineage_folder_for_project(lid, 'project_test')
    readme = folder / 'README.md'
    readme.unlink()
    (folder / 'LINEAGE.md').write_text('keep')
    with db.transaction() as conn:
        conn.execute('UPDATE lineages SET description=%s, title=%s WHERE lineage_id=%s',
                     (migration.OLD_PREFIX + 'Original', 'Renamed', lid))
    preview = migration.migrate(db)
    assert preview['lineages'][lid] == {'missing': ['README.md'], 'replace_description': True}
    assert not readme.exists()
    assert migration.migrate(db, apply=True)['lineages'][lid] == preview['lineages'][lid]
    assert '# Renamed' in readme.read_text()
    assert (folder / 'LINEAGE.md').read_text() == 'keep'
    assert lid not in migration.migrate(db)['lineages']
    with db.read() as conn:
        assert conn.execute('SELECT description FROM lineages WHERE lineage_id=%s', (lid,)).fetchone()[0] == 'Resident Lineage：Original'


def test_missing_workspace_registration_and_user_description(future_creation_store):
    from management_common.directory_dependencies import prepare_write
    from management_portal.resources.workspace_store import get_workspace_store
    from management_portal.society_service import resident_catalog

    lid = 'lineage_91554e604a16'
    db = resident_catalog.get_catalog().state_store.database
    store = get_workspace_store()
    path = migration.lineage_folder_for_project(lid, 'project_test')
    path.parent.mkdir(parents=True)
    old = migration.OLD_PREFIX + 'User text'
    with db.transaction() as conn:
        prepare_write(conn)
        conn.execute("""INSERT INTO lineages(lineage_id, project_id, directory_json, title, description)
                        VALUES (%s, %s, jsonb_build_object('owner_id', %s::text), %s, %s)""",
                     (lid, 'project_test', lid, 'Test', old))
    preview = migration.migrate(db)['lineages'][lid]
    assert preview['register_workspace'] and preview['preserve_description']
    assert not path.exists()
    assert migration.migrate(db, apply=True)['lineages'][lid] == preview
    assert migration.migrate(db)['lineages'][lid] == {'preserve_description': True}
    with db.read() as conn:
        assert store.owned_binding(lid, path / 'workspace', connection=conn)
        assert conn.execute('SELECT description FROM lineages WHERE lineage_id=%s', (lid,)).fetchone()[0] == old


def test_absent_lineage_tree_is_seeded(tmp_path):
    folder = tmp_path / 'example'
    row = {'title': 'Example'}
    migration.folder_entries(row, tmp_path, folder, apply=False)
    assert not folder.exists()
    migration.folder_entries(row, tmp_path, folder, apply=True)
    assert (folder / 'workspace/HDD').is_dir()
    assert (folder / 'workspace/README.md').is_file()
    assert migration.folder_entries(row, tmp_path, folder, apply=True) == []


@pytest.mark.parametrize('component', ['project', 'project/agents', 'project/agents/lineage', 'project/agents/lineage/workspace'])
def test_links_block_repair_without_external_writes(tmp_path, component):
    outside = tmp_path / 'outside'
    outside.mkdir()
    area = tmp_path / 'area'
    link = area / component
    link.parent.mkdir(parents=True)
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises((ValueError, OSError)):
        migration.folder_entries({'project_id': 'project'}, area, area / 'project/agents/lineage', apply=True)
    assert list(outside.iterdir()) == []


def test_only_exact_proven_template_changes():
    old = migration.OLD_PREFIX + 'Original'
    evidence = [('Original', False)]
    assert migration.replacement(old + ' ', evidence) is None
    assert migration.replacement(old, []) is None
    assert migration.replacement(old, evidence * 2) is None
    assert migration.replacement(old, [('Original', True)]) == ''


def test_scoped_repair_refuses_reserved_tree(future_creation_store, monkeypatch):
    from management_common.directory_cleanup_store import get_directory_cleanup_store
    from management_portal.society_service import lineage_storage, resident_domain, resident_catalog

    monkeypatch.setattr(lineage_storage, 'lineage_folder_for_project', migration.lineage_folder_for_project)
    lid = resident_domain.register_resident({'title': 'Scoped', 'project_id': 'project_test'},
                                           'sample_admin')['lineage_id']
    root = migration.lineage_folder_for_project(lid, 'project_test')
    (root / 'README.md').unlink()
    db = resident_catalog.get_catalog().state_store.database
    cleanup = get_directory_cleanup_store()
    with db.transaction() as conn:
        cleanup.reserve(root / 'workspace', operation_id='active-move', purpose='move', connection=conn)
    result = migration.migrate(db, apply=True, lineage_ids=[lid])
    assert 'reserved' in result['lineages'][lid]['conflict']
    assert not (root / 'README.md').exists()
    missing = 'lineage_000000000001'
    result = migration.migrate(db, lineage_ids=[missing])
    assert result['inspected'] == 0 and set(result['lineages']) == {missing}

@pytest.mark.parametrize('failure', ['descriptor', 'index'])
def test_committed_description_replays_through_resource_owner(
        future_creation_store, projection, monkeypatch, failure):
    from management_portal.society_service import (
        lineage_aggregate, lineage_state, lineage_storage, resident_catalog,
        resident_domain, resource_client,
    )
    monkeypatch.setattr(lineage_storage, 'lineage_folder_for_project', migration.lineage_folder_for_project)
    lid = resident_domain.register_resident({'title': 'Replay', 'project_id': 'project_test'},
                                           'sample_admin')['lineage_id']
    db = resident_catalog.get_catalog().state_store.database
    old = migration.OLD_PREFIX + 'Replay'
    new = 'Resident Lineage：Replay'
    with db.transaction() as conn:
        conn.execute('UPDATE lineages SET description=%s WHERE lineage_id=%s', (old, lid))

    # Replace the registration fixture's synthetic ResourceService with the
    # real descriptor, registry and index owners in this disposable database.
    monkeypatch.setattr(resource_client, 'get_resource_service', lambda: projection.service)
    monkeypatch.setattr(resource_client, 'sync_lineage', sync_lineage)
    monkeypatch.setattr(lineage_state, '_sync_lineage_resource_identity', _sync_lineage_resource_identity)
    _sync_lineage_resource_identity(lineage_aggregate.read_lineage_state(lid))
    index = projection.service._index()
    assert index.store.internal_get(lid)['summary'] == old

    def unavailable(*args, **kwargs):
        raise RuntimeError('injected resource outage')

    with monkeypatch.context() as patch:
        if failure == 'index':
            patch.setattr(index, 'project_updated', unavailable)
        else:
            patch.setattr(projection.service, 'sync_collaboration_resources', unavailable)
        first = migration.migrate(db, apply=True, lineage_ids=[lid])['lineages'][lid]
    assert first['replace_description'] and 'pending' in first['conflict']
    committed = lineage_aggregate.read_lineage_state(lid)
    assert committed['description'] == new
    assert index.store.internal_get(lid)['summary'] == old
    expected = new if failure == 'index' else old
    assert projection.descriptors.get(lid)['summary'] == expected
    assert projection.registry.get('domain_live_sources', lid)['summary'] == expected

    for apply in (False, True):
        assert migration.migrate(db, apply=apply, lineage_ids=[lid])['lineages'][lid] == {'publish_description': True}
    assert lineage_aggregate.read_lineage_state(lid)['revision'] == committed['revision']
    assert projection.registry.get('domain_live_sources', lid)['summary'] == new
    assert projection.descriptors.get(lid)['summary'] == new
    assert index.store.internal_get(lid)['summary'] == new
    assert projection.service.get(lid, actor='sample_admin')['summary'] == new
    assert migration.migrate(db, lineage_ids=[lid])['lineages'] == {}
