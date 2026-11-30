"""Shared test fixtures for permission entrypoints."""

from types import SimpleNamespace
import pytest
from management_portal.workbench_projections.store import Store


APP = "workbench_111111111111"


LINEAGE = "lineage_111111111111"


R = "resident_111111111111"


@pytest.fixture
def checkpoint_entries(tmp_path):
    store = Store()
    app = store.create(APP, {
        "title": "权限测试", "html": "<h1>权限测试</h1>",
        "bindings": {"main": {"lineage_id": LINEAGE, "residents": {"designer": R}}},
    }, "alice")
    yield SimpleNamespace(store=store, app=app)
