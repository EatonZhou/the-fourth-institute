"""Shared test fixtures for project workbench deletion."""

from management_portal.workbench.store import Store
from tests.support.project_deletion_test_support import _configure_project


APP = 'workbench_aaaaaaaaaaaa'


def setup_project(monkeypatch, tmp_path):
    root, *_ = _configure_project(monkeypatch, tmp_path)
    store = Store()
    store.create(APP, {'title': 'Music', 'html': '<p>music</p>', 'project_ids': ['Example']}, 'alice')
    return root, store
