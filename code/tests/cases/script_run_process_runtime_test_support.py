"""Shared test fixtures for script run process runtime."""

import pytest
from management_portal.society_service.script_runs import service
from tests.cases.resident_creation_test_support import (
    future_creation_store, resident_domain, _new_session_payload,  # noqa: F401
)


@pytest.fixture
def script_lineage(future_creation_store):
    return resident_domain.register_resident(
        _new_session_payload('Native script process'), 'sample_admin',
    )['lineage_id']


def script_fixture(tmp_path, source, **config):
    script = tmp_path / 'payload.py'
    script.write_text(source)
    root = tmp_path / 'script_run_process_test'
    (root / 'io/artifacts').mkdir(parents=True)
    return root, {'runtime': 'python', 'path': str(script), 'cwd': str(tmp_path),
                  'run_dir': str(root), 'script_run_id': root.name,
                  'process_tree_id': service._payload_tree(root.name), **config}
