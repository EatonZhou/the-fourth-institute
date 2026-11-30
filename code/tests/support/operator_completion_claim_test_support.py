"""Shared test fixtures for operator completion claim."""

from contextlib import nullcontext
from copy import deepcopy
from threading import get_ident
from types import SimpleNamespace
import pytest
from management_common.principal.principal_core import OperationIdentity
from management_portal.society_service.lineage import program_execution as owner
from management_portal.society_service.lineage import operator_runtime as runtime
from management_portal.society_service.lineage import execution_authority as locks
from management_portal.society_service.lineage import primitives as lineage_primitives
from tests.support.lineage_operator_runtime_test_support import lineage_id, _invocation, OPERATOR_ID, EXECUTOR_ID, TARGET_ID


@pytest.fixture
def completion(lineage_id, tmp_path, monkeypatch):
    event = lineage_primitives.make_event('resident.work_finished',
        identity=OperationIdentity.for_actor('sample_admin').to_dict(),
        payload={'trigger_step_id': 'step_test'})
    pending = {**_invocation('msg_claim', event.id), 'program': True, 'event': event.to_dict()}
    runtime.update_pending_delivery(lineage_id, OPERATOR_ID, pending)
    graph = {'lineage_id': lineage_id, 'nodes': [{'id': EXECUTOR_ID}, {'id': TARGET_ID}],
             'program': {'operator_executors': {EXECUTOR_ID: [OPERATOR_ID]},
                         'packet_operators': {OPERATOR_ID: {'kind': 'selector'}},
                         'wires': [{'id': 'wire_output', 'source': OPERATOR_ID,
                                    'target': TARGET_ID, 'kind': 'route', 'config': {}}]}}
    def gate(_):
        return locks.execution_authority(lineage_id, root=tmp_path)
    def resume(*_):
        assert locks._OWNERS[lineage_id] == get_ident()
        return 'sample_admin'
    ports = SimpleNamespace(state=SimpleNamespace(
        read_lineage=lambda *a, **k: deepcopy(graph), lineage_scope=lambda _: nullcontext(),
        lineage_execution_authority=gate, resume_program_execution_principal=resume))
    monkeypatch.setattr(owner, '_compiled_program', lambda g: g['program'])
    return SimpleNamespace(lid=lineage_id, pending=pending, graph=graph, gate=gate, ports=ports)
