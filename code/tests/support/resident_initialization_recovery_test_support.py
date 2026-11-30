"""Shared test fixtures for resident initialization recovery."""

import pytest
from management_portal.society_service.resident import domain as resident_domain, execution_domain as resident_execution_domain, session_backend_domain as resident_session_backend_domain, record_domain as resident_record_domain, input_queue_domain as resident_input_queue_domain
from management_portal.execution.agent_data.data_store import get_agent_data_store
from tests.support.agent_data_test_support import register_session
from tests.support.resident_creation_test_support import future_creation_store, _new_session_payload, _activate_created_resident
from tests.support.resident_fork_context_delivery_test_support import _record_provider_turn
from management_portal.society_service.domain_ports import execution_port
from management_portal.execution.agent_data.data_session_capture import persist_provider_compaction
import hashlib


@pytest.fixture
def compacted_child(future_creation_store, monkeypatch):
    source = resident_domain.register_resident(_new_session_payload('Initialization source'), 'sample_admin')
    source = _activate_created_resident(source['resident_id'])
    _record_provider_turn(get_agent_data_store(), source, 0)
    child = resident_domain.create_resident_compacted_context_fork(source['resident_id'], 'sample_admin', backend_route_id='one')
    record = resident_record_domain.find_resident(child['resident_id'])
    register_session(record, '01a00000-0000-7000-8000-000000000918', backend_route_id='one')
    monkeypatch.setattr(resident_input_queue_domain, 'acknowledge_execution', lambda _: True)
    return record


def fail_initialization(record, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError('execution worker lease expired after backend execution started')
    monkeypatch.setattr(resident_session_backend_domain, 'run_backend_session_operation', fail)
    prepared = resident_execution_domain._prepare_resident_continuation(record)
    assert prepared
    resident_execution_domain.run_resident_execution(*prepared)
    return resident_record_domain.find_resident(record['resident_id'])


def candidate_backend(calls, *, fail_compact=False, lost_create=False):
    """Only replace native I/O; production owner, requests and AgentData stay real."""
    def operation(**kw):
        calls.append(kw)
        store = get_agent_data_store()
        eid = 'execution-' + hashlib.sha256(kw['operation_id'].encode()).hexdigest()[:24]
        if kw['operation'] == 'create':
            execution_port.sessions().bind_session(kw['binding_id'], provider='codex', backend_route_id='one',
                                                  backend_session_id='01a00000-0000-7000-8000-000000000919')
        binding = execution_port.sessions().provider_binding(kw['binding_id'])
        store.begin_execution(execution_id=eid, agent_id=kw['agent_id'], actor_ref=kw['actor'], provider='codex', started_at='2026-10-19T00:00:00Z')
        store.bind_execution_provider_session(eid, provider_session_ref=binding['provider_session_ref'])
        if kw['operation'] == 'compact' and fail_compact:
            store.finish_execution(eid, status='failed')
            raise RuntimeError('native outcome unknown after lost Worker')
        if kw['operation'] == 'compact':
            persist_provider_compaction(store, provider_session_ref=binding['provider_session_ref'], agent_id=kw['agent_id'],
                operation_id=eid, actor_ref=kw['actor'], provider='codex', created_at='2026-10-19T00:00:00Z',
                content={'replacement_history': [{'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'frozen summary'}]}]})
        store.finish_execution(eid, status='completed')
        if kw['operation'] == 'create' and lost_create:
            raise ConnectionError('completed create reply lost')
        return {'backend_session_id': binding['backend_session_id'], 'usage': {}}
    return operation


def execute(record):
    prepared = resident_execution_domain._prepare_resident_continuation(resident_record_domain.find_resident(record['resident_id']))
    assert prepared
    resident_execution_domain.run_resident_execution(*prepared)
    return resident_record_domain.find_resident(record['resident_id'])
