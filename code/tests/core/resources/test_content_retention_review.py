"""Transient receipt reads preserve ordering, ownership and transactional visibility."""

import pytest

from management_portal.resources.content_changes import ContentChangeStore
from tests.support.feature_storage_installation_support import configured, runtime


def test_execution_reads_keep_ownership_and_transactional_visibility(configured):
    store = ContentChangeStore()
    store.install()
    for actor, change in (("owner", "first"), ("other", "second")):
        store.append("execution", actor, {"change_id": change})
    assert store.for_execution("execution", "owner") == [{"change_id": "first"}]
    assert store.for_execution("other-execution", "owner") == []
    with (
        pytest.raises(RuntimeError, match="rollback"),
        store.database.transaction() as conn,
    ):
        store.append("execution", "owner", {"change_id": "temporary"}, connection=conn)
        raise RuntimeError("rollback")
    store.install()
    assert store.for_execution("execution", "owner") == [{"change_id": "first"}]
    assert store.for_execution("execution", "other") == [{"change_id": "second"}]
