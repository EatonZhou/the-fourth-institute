"""Registration-control owner facts keep raw values and offline conflicts atomic."""
import pytest
from management_portal.resources import registration_control_store as owner
from management_portal.resources.registry_store import get_registry_store
from tests.support.directory_fixture_support import directory_owners
pytestmark = pytest.mark.isolated_storage_shape


def test_raw_values_and_revisions_survive_explicit_offline_import(directory_owners):
    store = get_registry_store()
    schema = store.database.schema
    originals = [
        (owner.KINDS[0], "repo:/private/path", 120, {"resource_type": "repo", "path": "/private/path", "future": [None, False, 0]}),
        (owner.KINDS[1], "receipt", 121, {"actor": "original", "future": {"opaque": "kept"}}),
    ]
    import json
    with store.database.transaction() as c:
        for kind, key, revision, document in originals:
            c.execute(f'INSERT INTO "{schema}".registry_documents VALUES (%s,%s,%s,%s::jsonb)', (kind,key,revision,json.dumps(document)))
        assert owner.import_restored(c, schema) == 2
        assert owner.import_restored(c, schema) == 0
    for kind,key,revision,document in originals:
        assert store.get(kind,key) == document
        with store.database.readonly_snapshot() as c:
            assert c.execute(f'SELECT revision FROM "{schema}".{owner.TABLE} WHERE collection=%s AND document_id=%s',(kind,key)).fetchone()[0] == revision
    with store.database.transaction() as c:
        c.execute(f'INSERT INTO "{schema}".registry_documents VALUES (%s,%s,120,%s::jsonb)', (originals[0][0],originals[0][1],json.dumps({"future": [None,0,0]})))
    with pytest.raises(ValueError, match="disagree"):
        with store.database.transaction() as c:
            owner.import_restored(c,schema)
    assert store.get(originals[0][0],originals[0][1]) == originals[0][3]
    with store.database.readonly_snapshot() as c:
        assert c.execute(f'SELECT count(*) FROM "{schema}".registry_documents WHERE collection=%s',(owner.KINDS[0],)).fetchone()[0] == 1


def test_private_controls_never_travel_as_selected_or_frozen_rows():
    from management_portal.distribution.database import _private_runtime_fact
    for kind in owner.KINDS:
        assert _private_runtime_fact("resource_registry", "registry_documents", {"collection":kind})
        assert _private_runtime_fact("resource_registry", owner.TABLE, {"collection":kind})
    assert not _private_runtime_fact("resource_registry", "repo_records", {"collection":"repo"})
