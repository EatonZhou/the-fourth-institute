"""Creation proves the imported history is frozen before applying feature defaults.

:module: operations.deployment
"""
from tests.support.runtime_configuration_support import configure_runtime, configure_service_mode, configure_socket, configure_option
from management_common.runtime_configuration import configuration
from pathlib import Path
import json

import pytest

from management_common.instance.manifest import load
from scripts import tfi_release_install as installer
from tests.support.instance_test_support import write_instance


@pytest.fixture
def boundary(tmp_path, monkeypatch):
    instance = load(write_instance(tmp_path / "instance"))
    manifest = {"run_id": "fixture", "supervisor_resident_id": "supervisor", "feature_resolution": {"valid": True}}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    children = []

    def child(selected, script, *arguments, timeout=1800):
        children.append(arguments)
        if arguments[0] == "verify-frozen":
            return json.dumps({"passed": True, "violations": {"old_work": 0}})
        return json.dumps({"status": "initialized", "work_dispatched": False})
    monkeypatch.setattr(installer, "code_child", child)
    evidence = tmp_path / "verified.json"
    evidence.write_text(json.dumps({"run_id": "fixture", "supervisor_resident_id": "supervisor",
                                    "manifest_sha256": installer.digest(path), "passed": True,
                                    "violations": {"old_work": 0}}))
    return instance, manifest, path, evidence, children


def test_foreign_or_failed_evidence_never_dispatches_the_helper(boundary):
    instance, manifest, path, evidence, children = boundary
    original = json.loads(evidence.read_text())
    for changes in ({"manifest_sha256": "b" * 64}, {"run_id": "foreign"}, {"passed": False},
                    {"violations": {"old_work": 1}}):
        evidence.write_text(json.dumps({**original, **changes}))
        with pytest.raises(ValueError, match="Freeze evidence"):
            installer.initialize_features(instance, path, manifest, evidence)
    assert children == []
    evidence.write_text(json.dumps(original))
    assert installer.initialize_features(instance, path, manifest, evidence)["status"] == "initialized"
    assert children == [("initialize", str(path))]


def test_supervised_bundle_requires_resident_evidence(boundary):
    instance, manifest, path, evidence, children = boundary
    with pytest.raises(ValueError, match="--freeze-evidence"):
        installer.initialize_features(instance, path, manifest)
    assert children == []


def test_unsupervised_bundle_verifies_frozen_history_first(boundary, monkeypatch):
    instance, manifest, path, evidence, children = boundary
    manifest = {**manifest, "supervisor_resident_id": ""}
    installer.initialize_features(instance, path, manifest)
    assert [arguments[0] for arguments in children] == ["verify-frozen", "initialize"]


def test_initialization_that_dispatches_work_is_rejected(boundary, monkeypatch):
    instance, manifest, path, evidence, children = boundary
    monkeypatch.setattr(installer, "code_child", lambda *a, **k: json.dumps({"work_dispatched": True}))
    with pytest.raises(ValueError, match="dispatch"):
        installer.initialize_features(instance, path, manifest, evidence)




@pytest.mark.parametrize("rollback", [False, True])
def test_directory_initialization_from_raw_empty_database(monkeypatch, rollback):
    """The real installer has a raw connection, not a schema-creating pool."""
    import uuid
    import psycopg
    from management_common.portal.database import portal_database_url, _database_schema
    from scripts.tfi_release_initialization import initialize_directory_dependencies

    from management_common.runtime_configuration import configuration
    configure_runtime(database_namespace=configuration().database_namespace + '_fresh_' + uuid.uuid4().hex[:8])
    schema = _database_schema("directory_lifecycle")
    tasks = _database_schema("business_tasks")
    with psycopg.connect(portal_database_url(), autocommit=True) as connection:
        assert connection.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0] is None
        assert connection.execute("SELECT to_regnamespace(%s)", (tasks,)).fetchone()[0] is None
        try:
            with connection.transaction():
                result = initialize_directory_dependencies(connection)
                assert result["entries"] == 0
                assert connection.execute(
                    f'SELECT ready FROM "{schema}".directory_dependency_state WHERE singleton'
                ).fetchone()[0] is True
                assert connection.execute("SELECT to_regclass(%s)",
                                          (f'"{tasks}".tasks',)).fetchone()[0]
                assert initialize_directory_dependencies(connection) == result
                if rollback:
                    raise RuntimeError("abort installer transaction")
        except RuntimeError as exc:
            assert rollback and str(exc) == "abort installer transaction"
        exists = connection.execute("SELECT to_regnamespace(%s)", (schema,)).fetchone()[0]
        assert bool(exists) is not rollback
        tasks_exist = connection.execute("SELECT to_regnamespace(%s)", (tasks,)).fetchone()[0]
        assert bool(tasks_exist) is not rollback


def test_import_refreshes_chat_positions_from_the_restored_trace():
    from management_portal.execution.agent_data.data_store import AgentDataStore
    from scripts.tfi_release_initialization import refresh_imported_chat
    from tests.support.chat_position_index_test_support import _message

    store = AgentDataStore()
    agent = 'imported-resident'
    store.display_chat_message(agent, _message('restored-message'))
    trace = store.trace_sequence_id(agent)
    with store.database.transaction() as conn:
        conn.execute('DELETE FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s)', (trace,))
        conn.execute('UPDATE sequences SET projected_chat_revision=-1 WHERE sequence_id=%s', (trace,))
    import psycopg
    with psycopg.connect(store.database.dsn, autocommit=True) as target:
        refresh_imported_chat(target)
    with store.database.read() as conn:
        positions = conn.execute(
            'SELECT message_id FROM chat_message_positions WHERE sequence_key=sequence_key_of(%s)', (trace,)
        ).fetchall()
        assert [row['message_id'] for row in positions] == ['restored-message']
