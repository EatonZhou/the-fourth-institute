"""Artifact layout installation preserves a single authority and guarded writes."""
import pytest
from psycopg.errors import UndefinedTable, InvalidSchemaName
from management_common.portal.database import _database_schema
from management_common.directory import retention_layout as layout
from management_common.directory.retention import RetentionStore
from management_common.directory import dependencies as deps
from tests.support.directory_fixture_support import directory_owners


def test_fresh_owner_install_and_alias_guard(directory_owners,tmp_path):
    s=RetentionStore();s.install()
    p=tmp_path/'owned';p.mkdir()
    s.declare(p,category='object_data',owner_id='resource')
    with s.database.read() as c:
        old = f'"{_database_schema("directory_retention")}".artifacts'
        new = layout.physical_table(c)
        assert c.execute("SELECT to_regclass(%s)", (old,)).fetchone()[0] is None
        assert c.execute(f"SELECT owner_id FROM {new} WHERE owner_id='resource'").fetchone()[0] == 'resource'
        deps.require_ready(c)
    with pytest.raises((UndefinedTable, InvalidSchemaName)):
        with s.database.transaction() as c:
            c.execute(f"UPDATE {old} SET owner_id='wrong'")
    s.install()
    assert p.is_dir()
