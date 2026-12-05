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
    from psycopg.types.json import Jsonb
    with store.database.transaction() as c:
        for kind, key, revision, document in originals:
            c.execute("INSERT INTO registration_control_records VALUES (%s,%s,%s,%s)",
                      (kind, key, revision, Jsonb(document)))
        assert owner.import_restored(c, schema) == 0
        assert owner.import_restored(c, schema) == 0
    for kind,key,revision,document in originals:
        assert store.get(kind,key) == document
        with store.database.readonly_snapshot() as c:
            assert c.execute(f'SELECT revision FROM "{schema}".{owner.TABLE} WHERE collection=%s AND document_id=%s',(kind,key)).fetchone()[0] == revision


def test_private_controls_never_travel_as_selected_or_frozen_rows():
    from management_portal.resources.state_inventory import STATE

    policies = {table.name: table.export for table in STATE.tables}
    assert policies["resource_registry." + owner.TABLE] == "clear"
    assert policies["resource_registry.repo_records"] == "keep"
