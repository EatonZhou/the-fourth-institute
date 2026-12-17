"""Shared test fixtures for script run process runtime."""

import pytest
from management_portal.society_service.script_runs import service
from tests.support.resident_creation_test_support import future_creation_store, resident_domain, _new_session_payload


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

def admitted_runner(command, identifier, environment=None):
    """Use only the isolated test database, including in detached probes."""
    from tests.support.runtime_configuration_support import child_database_environment
    from management_portal.society_service.script_runs import store
    store.admit(dict(script_run_id=identifier, status="running", started_at=service.now(),
                     lineage_id="lineage_aaaaaaaaaaaa", caller_id="sample_admin", unit="test"))
    env = child_database_environment()
    if environment is not None:
        env = {**environment, **{k: v for k, v in env.items() if k.startswith("TFI_PYTEST_CHILD_")}}
    bootstrap = """
import os, runpy, sys
from tests.support.runtime_configuration_support import bind_child_database
bind_child_database()
for key in list(os.environ):
    if key.startswith("TFI_PYTEST_CHILD_"):
        del os.environ[key]
mode, target = sys.argv[1:3]
sys.argv = [target] + sys.argv[3:]
if mode == '-c':
    exec(target)
else:
    runpy.run_module(target, run_name='__main__')
"""
    return [command[0], '-c', bootstrap, *command[1:]], env
