"""Shared test fixtures for project workbench deletion."""

from management_portal.workbench.store import Store
from tests.support.project_deletion_test_support import _configure_project


APP = 'workbench_aaaaaaaaaaaa'


def setup_project(monkeypatch, tmp_path):
    root, *_ = _configure_project(monkeypatch, tmp_path)
    from management_portal.resources import project_registry
    with project_registry.mutate() as registry:
        registry["projects"].append({"id": "Other", "path": str(tmp_path / "Other"),
                                     "directory": {"owner_id": "Other"}})
    store = Store()
    store.create(APP, {'title': 'Music', 'html': '<p>music</p>', 'project_ids': ['Example']}, 'alice')
    return root, store
