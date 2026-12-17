"""Concurrent Test processes share a durable slot for each module.

:module: operations.test-workbench
"""
import subprocess
import sys

import pytest

from management_portal.features.test_framework.catalog import ROOT
from management_portal.features.test_framework.tau_residents import TauResidentAssignments
from tests.support.runtime_configuration_support import BIND_CHILD_DATABASE, child_database_environment


def test_concurrent_executors_share_slot_and_keep_all_residents(tmp_path):
    """各进程为同一模块取得同一个槽位，记录其他模块时不会互相覆盖。"""
    code = BIND_CHILD_DATABASE + """
import sys
from pathlib import Path
from management_portal.features.test_framework.tau_residents import TauResidentAssignments
store = TauResidentAssignments(Path(sys.argv[1]))
print(store.assignment('shared')['slot_id'])
store.record_identity(sys.argv[2], resident_id='r-' + sys.argv[2], lineage_id='lineage')
"""
    children = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path), str(i)],
                env=child_database_environment(), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True) for i in range(4)]
    try:
        slots = []
        for child in children:
            output, errors = child.communicate(timeout=30)
            assert child.returncode == 0, errors
            slots.append(output.strip())
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    store = TauResidentAssignments(tmp_path)
    assert set(slots) == {store.assignment("shared")["slot_id"]}
    assert {a["resident_id"] for a in store.registered()} == {f"r-{i}" for i in range(4)}
    assert not (tmp_path / 'tau-residents.json').exists()


def test_assignment_scopes_rotation_and_stale_receipts(tmp_path, monkeypatch):
    """跨部署和测试身份隔离，过期创建回执不能覆盖轮换后的槽位。"""
    from management_portal.features.test_framework import tau_residents

    store = TauResidentAssignments(tmp_path / "dev")
    first = store.assignment("module")
    assert first != TauResidentAssignments(tmp_path / "release").assignment("module")
    with monkeypatch.context() as patch:
        patch.setattr(tau_residents, "TAU_ACTOR", "second")
        assert store.assignment("module") != first
    second = store.rotate("module", changed_by="operator")
    with pytest.raises(RuntimeError, match="槽位已更换"):
        store.record_identity("module", resident_id="old", lineage_id="lineage", expected_slot_id=first["slot_id"])
    assert store.assignment("module") == second
