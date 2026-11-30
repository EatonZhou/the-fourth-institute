"""Shared test fixtures for resident account switch protocol."""

from __future__ import annotations
from management_portal.society_service.resident import backend as resident_backend
from management_portal.society_service.domain_ports import execution_port
from tests.support.session_restart_test_support import _restart_domain
from management_portal.execution.agent_data.data_store import AgentDataStore


def _effective_history(agent_id):
    store = AgentDataStore()
    obsolete = store.put_segment(segment_type='input', content='pre-compaction secret')
    compact = store.put_segment(segment_type='compaction', content_type='application/json', content={
        'replacement_history': [{'type': 'message', 'role': 'user', 'content': [
            {'type': 'input_text', 'text': 'kept summary'},
            {'type': 'input_image', 'image_url': 'data:image/png;base64,ZmFrZQ=='},
        ]}],
    })
    tool = store.put_segment(segment_type='tool', content_type='application/json', content={
        'tool_name': 'inspect', 'call_id': 'original-call', 'input': {'path': '/a'}, 'result': 'done',
    })
    store.append_agent_segments(agent_id, [obsolete, compact, tool], actor_ref='test')
    return store, [compact, tool]


def _fresh_bound_domain(monkeypatch):
    from management_portal.execution.session.manager import SessionManager

    real_session_record = resident_backend.session_record
    record, operations, saved = _restart_domain(monkeypatch)
    record['session_state'] = 'active'
    store = AgentDataStore()
    sessions = SessionManager(agent_data=store)
    binding_id = resident_backend.execution_binding_id(record)
    source = store.provider_binding(binding_id)
    store.delete_provider_binding(binding_id, expected_provider_session_ref=source['provider_session_ref'])
    old = store.ensure_provider_session(provider='codex', backend_route_id='zero',
                                        backend_session_id='old-native-thread',
                                        agent_id=record['resident_id'], actor_ref='test')
    store.bind_provider_session(resident_backend.execution_binding_id(record), old['provider_session_ref'])
    monkeypatch.setattr(execution_port, 'sessions', lambda: sessions)
    monkeypatch.setattr(resident_backend, 'session_record', real_session_record)
    resets = []
    def reset(agent_id, **kwargs):
        resets.append((agent_id, kwargs))
        return store.reset_provider_context(agent_id, **kwargs)
    monkeypatch.setattr(execution_port, 'reset_provider_context', reset)
    return record, operations, saved, store, resets
