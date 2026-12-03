"""Recovery evidence must not stall authoring or settle a replaced input.

:importance: P2


:module: lineage.service
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

from management_common.principal.principal_core import OperationIdentity
from management_portal.society_service.lineage import domain as lineage_domain, instruction_context as lineage_instruction_context, program_edits as lineage_program_edits
from management_portal.society_service.lineage import execution_authority as authority
from management_portal.society_service.lineage import program_observations as lineage_program_observations, program_resident_inputs as lineage_program_resident_inputs
from management_portal.society_service.lineage import program_terminal_reconciliation as terminal
from tests.support import society_service_test_support as support
from tests.support.lineage_program_runtime_integration_test_support import runtime_store, ACTOR, WORK_A, _component, _wire, _worker


def test_completion_evidence_and_response_projection_release_admission(tmp_path, monkeypatch):
    """读取完成证据时不持执行准入锁"""
    support._install_isolated_portal_access(monkeypatch)
    lid, rid = "lineage_111111111111", "resident_111111111111"
    graph = {"lineage_id": lid, "nodes": [{"id": rid}], "program": {}}
    reading, release, edited = Event(), Event(), Event()
    observed = []
    def gate(_):
        return authority.execution_authority(lid, root=tmp_path)
    def completion(*_):
        reading.set()
        assert release.wait(5)
        return {"message_id": "old", "completed_at": "2026-10-15T00:00:00Z"}
    def edit():
        with gate(lid):
            graph["program"] = {"revision": "changed during read"}
            edited.set()
    monkeypatch.setattr(terminal, "_compiled_program", lambda _: {})
    monkeypatch.setattr(terminal.lineage_program_event_scope, "resident_completion_subscriptions",
                        lambda *_: [("source", [rid], False, ["target"])])
    monkeypatch.setattr(lineage_program_observations, "observe_resident_completion", lambda *a, **k: observed.append(k) or {"status": "unchanged"})
    monkeypatch.setattr(terminal, "reconcile_terminal_absorption_edges", lambda *a, **k: 0)
    ports = terminal.ProgramTerminalPorts(
        state=SimpleNamespace(read_lineage=lambda *a, **k: deepcopy(graph), ensure_manager=lambda *_: None,
                              lineage_scope=lambda _: nullcontext()),
        resident=SimpleNamespace(node_has_active_execution=lambda *_: False,
                                 latest_completed_message_reference=completion, node_resident_id=lambda n: n["id"],
                                 handle_resident_message_completion=lambda *a, **k: {}),
        flow=SimpleNamespace(drain_program_event_wire_backlog=lambda *_: {}),
        directory=SimpleNamespace(lineage_execution_authority=gate),
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(terminal.reconcile_runtime_with_authority, lid, "sample_admin", ports=ports)
        try:
            assert reading.wait(5), future.result() if future.done() else "read never began"
            changing = pool.submit(edit)
            assert edited.wait(5), "Evidence IO held the execution admission lock"
        finally:
            release.set()
        changing.result()
        future.result()
    # The definition changed while the evidence was read, so none of it is consumed.
    assert observed == []


def test_recovery_with_nothing_to_settle_only_drains(monkeypatch):
    """没有可结算的 handoff 时，恢复不读定义、不取准入锁、不生成完整视图，只排空积压；不排空时什么都不做"""
    lid = "lineage_111111111111"
    graph = {"lineage_id": lid, "nodes": [], "program": {}}
    reads, gates, drains = [], [], []
    ports = terminal.ProgramTerminalPorts(
        state=SimpleNamespace(read_lineage=lambda *a, **k: reads.append(1) or deepcopy(graph),
                              ensure_manager=lambda *_: None, lineage_scope=lambda _: nullcontext(),
                              get_lineage=lambda *_: pytest.fail("recovery has no reader for a full Lineage view")),
        resident=SimpleNamespace(node_resident_id=lambda n: n["id"], handle_resident_message_completion=lambda *_: {}),
        flow=SimpleNamespace(drain_program_event_wire_backlog=lambda *a, **k: drains.append(1) or {}),
        directory=SimpleNamespace(lineage_execution_authority=lambda _: gates.append(1) or nullcontext()),
    )
    monkeypatch.setattr(terminal, "_compiled_program", lambda _: pytest.fail("recovery compiles nothing"))
    result = terminal.reconcile_runtime_with_authority(lid, "sample_admin", ports=ports, recovery_only=True)
    assert (len(reads), len(gates), len(drains)) == (0, 0, 1)
    assert "lineage" not in result
    terminal.reconcile_runtime_with_authority(lid, "sample_admin", ports=ports, recovery_only=True, drain=False)
    assert (len(reads), len(gates), len(drains)) == (0, 0, 1)
