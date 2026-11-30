"""Artifact layout installation preserves a single authority and guarded writes."""
import pytest
from management_common.directory import retention_layout as layout
from management_common.directory.retention import RetentionStore
from management_common.directory import dependencies as deps
from tests.support.directory_fixture_support import directory_owners


def test_fresh_owner_install_and_alias_guard(directory_owners,tmp_path):
    s=RetentionStore();s.install()
    p=tmp_path/'owned';p.mkdir()
    s.declare(p,category='object_data',owner_id='resource')
    with s.database.read() as c:
        old,new=layout.names()
        assert layout.kind(c,new)=='r' and layout.kind(c,old)=='v'
        assert [dict(r) for r in c.execute(f'SELECT * FROM {old}')] == [dict(r) for r in c.execute(f'SELECT * FROM {new}')]
        deps.require_ready(c)
    with pytest.raises(Exception,match='writer upgrade required'):
        with s.database.transaction() as c:
            c.execute(f"UPDATE {old} SET owner_id='wrong'")
    s.install()
    assert p.is_dir()
