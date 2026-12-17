"""Test state migration preserves run and TAU identities and deletes only verified copies.

:module: operations.test-framework
:design: decision_8273271b67b1
"""
from hashlib import sha256
import json

import pytest

from management_portal.features.test_framework.records import RunRecords
from management_portal.features.test_framework.storage import case_state, store, team_cleanup
from management_portal.features.test_framework.tau_residents import TAU_ACTOR, TauResidentAssignments
from management_portal.features.test_framework.tools.migrate_state import migrate


def put(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))


@pytest.fixture
def legacy(tmp_path):
    root = tmp_path / 'test-framework/dev'
    run_id = 'testrun_0123456789abcdef'
    put(root / 'runs.json', {'runs': [{'run_id': run_id, 'status': 'queued'}]})
    put(root / 'runs' / (run_id + '.json'), {
        'run_id': run_id, 'plan': {}, 'status': 'passed', 'output': 'original',
        'results': [{'details': {'evidence': ['framework-helper-cleanup.json']}}],
    })
    put(root / 'tau-residents.json', {'assignments': {
        'mod': {'module_id': 'mod', 'slot_id': 'fixed', 'actor': TAU_ACTOR, 'resident_id': 'resident-original'},
    }})
    case = root / 'run-artifacts' / run_id / 'module-mod' / 'test_0123456789ab'
    put(case / 'tau-invocation.json', {'safe_to_cleanup': False, 'handle': {'request_id': 'original'}})
    put(case / 'framework-helper-cleanup.json', {'complete': False})
    put(case / 'framework-helper-cleanup.before-recovery.json', {'complete': False, 'error': 'first'})
    put(case.parent.parent / 'team-cleanup/mod/team-cleanup.json', {
        'run_id': run_id, 'module_id': 'mod', 'teams': {'team': {'request': {'key': 'once'}}},
    })
    put(tmp_path / 'test-resource-cleanup' / (sha256(b'key').hexdigest() + '.json'),
        {'resource_id': 'sample', 'scope_key': 'key', 'key': 'once'})
    (root / 'runs.lock').touch()
    return root, run_id, case


def test_migration_reopen_cleanup_and_expiry(tmp_path, legacy):
    root, key, case = legacy
    runs = RunRecords(root)
    assert migrate(tmp_path, "check")["missing_before"] == 5 and not runs.run_ids()
    with pytest.raises(ValueError):
        migrate(tmp_path, "cleanup")
    assert migrate(tmp_path, "apply")["missing_before"] == 5
    assert migrate(tmp_path, "apply")["missing_before"] == 0
    assert runs.get(key)["output"] == "original"
    assert runs.recent_summaries()[0]["status"] == "passed"
    assert not RunRecords(root.parent / 'release').run_ids()
    assert TauResidentAssignments(root).assignment("mod")["slot_id"] == "fixed"
    with store().read() as connection:
        assert connection.execute("SELECT receipt FROM release_receipts WHERE scope_key='key'").fetchone()[0]["key"] == "once"
    assert case_state(case)["checkpoint"]["handle"]["request_id"] == "original"
    assert case_state(case)["original_cleanup"]["error"] == "first"
    team = case.parent.parent / "team-cleanup/mod"
    assert team_cleanup(team)["teams"]["team"]["request"]["key"] == "once"
    # An interrupted cleanup must be safely resumable.
    (case / "tau-invocation.json").unlink()
    (root / "runs.json").unlink()
    assert migrate(tmp_path, "cleanup")["retained_evidence"] == 1
    assert (case / "framework-helper-cleanup.json").is_file()
    assert not (root / "runs").exists() and not (root / "runs.lock").exists()
    assert not (root / "tau-residents.json").exists()
    assert migrate(tmp_path, "cleanup")["legacy_files"] == 0
    runs.delete_many([key])
    assert not case_state(case) and team_cleanup(team) is None


def test_migration_conflicts_and_live_runs_fail_closed(tmp_path, legacy):
    root, key, case = legacy
    detail = root / "runs" / (key + ".json")
    record = json.loads(detail.read_bytes())
    put(detail, {**record, "status": "running"})
    assert migrate(tmp_path, "check")["active"] == [key]
    with pytest.raises(ValueError):
        migrate(tmp_path, "apply")
    put(detail, record)
    migrate(tmp_path, "apply")
    RunRecords(root).append_output(key, "new")
    for mode in ("check", "apply", "cleanup"):
        with pytest.raises(ValueError):
            migrate(tmp_path, mode)
    assert RunRecords(root).get(key)["output"].endswith("new")
    assert (case / "tau-invocation.json").is_file() and detail.is_file()


def test_migration_refuses_aliases_and_orphan_details(tmp_path, legacy):
    root, key, case = legacy
    index = root / "runs.json"
    index.unlink()
    with pytest.raises(ValueError):
        migrate(tmp_path, "apply")
    index.symlink_to(root / "runs" / (key + ".json"))
    with pytest.raises(ValueError):
        migrate(tmp_path, "cleanup")
    assert index.exists() and not RunRecords(root).run_ids()


def test_invocation_and_recovery_checkpoint_share_commit(tmp_path, monkeypatch):
    """写入调用检查点失败时，组件不能留下孤立的调用句柄。"""
    from dataclasses import dataclass
    from management_portal.features.test_framework.runner_adapters import _TauCaseRun

    records = RunRecords(tmp_path)
    run = records.create({"campaign": "tau", "execution": {"groups": [{"group_id": "g"}]}}, "actor")
    run_id = run["run_id"]
    directory = tmp_path / "run-artifacts" / run_id / "module-g" / "case"

    @dataclass
    class Target:
        deployment: str = "dev"

    runner = _TauCaseRun(None, run_id=run_id, planned={}, run_dir=directory, actor="actor",
                         emit=lambda _: None, cancelled=lambda: False,
                         on_submitted=lambda h: records.update_group(run_id, "g", {"active_invocation": h}))
    runner.target = Target()
    with monkeypatch.context() as patch:
        def fail(*args):
            raise RuntimeError("checkpoint rejected")
        patch.setattr(runner, "save_checkpoint", fail)
        with pytest.raises(RuntimeError, match="checkpoint rejected"):
            runner._persist_active({"request_id": "first"})
    assert not records.get(run_id)["groups"][0]["active_invocation"]
    assert not case_state(directory)
    runner._persist_active({"request_id": "accepted"})
    persisted = records.get(run_id)["groups"][0]["active_invocation"]
    assert persisted["request_id"] == case_state(directory)["checkpoint"]["handle"]["request_id"] == "accepted"
