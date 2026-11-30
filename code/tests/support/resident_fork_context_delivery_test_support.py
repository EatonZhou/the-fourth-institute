"""Shared test fixtures for resident fork context delivery."""

from __future__ import annotations
from tests.support.agent_data_test_support import register_session
from management_portal.society_service.resident import backend as resident_backend
import json
from management_portal.execution.agent_data.data_store import get_agent_data_store


def _delivered_window(prepared):
    history = prepared['fork_context_input']
    assert history['prompt'] == prepared['actual_sent_prompt']
    items = [item['content'] for item in get_agent_data_store().fork_context_segments(history['segments'])]
    # String form is only a test assertion aid, never the wire representation.
    return json.dumps(items, ensure_ascii=False) + prepared['actual_sent_prompt']


def _compose_fixture(store, record, accepted, ids):
    """As the live writer does, consume the input instead of appending its revision."""
    from management_portal.execution.message_projection import wrap_message
    target = store.segment(ids[0])
    target_id = ids[0] + "_composed"
    store.transform_agent_segments(record['resident_id'], [accepted['segment_id']],
        segment_id=target_id, content=wrap_message(target['content']), actor_ref='portal',
        execution_id=target['execution_id'], operation_id=target['execution_id'],
        operation_type='provider_input.compose')
    sequence_id = store.trace_sequence_id(record['resident_id'])
    store.database.write(lambda connection: connection.execute(
        "DELETE FROM sequence_segments WHERE sequence_id = %s AND segment_id = %s", (sequence_id, ids[0]),
    ))
    ids[0] = target_id


def _record_provider_turn(store, record, index, *, question=None, answer=None, execution_id=None, final_message=None):
    """Record actual model context separately from the visible Chat fixture."""
    session_id = resident_backend.record_session_id(record)
    session = store.ensure_provider_session(
        provider='codex', backend_route_id='zero', backend_session_id=session_id,
        agent_id=record['resident_id'], actor_ref='sample_admin',
    )
    execution_id = execution_id or f'execution-fork-context-{record["resident_id"]}-{index}'
    turn_id = f'01a00000-0000-7000-8000-{index + 1:012d}'
    store.begin_execution(execution_id=execution_id, agent_id=record['resident_id'],
                          actor_ref='sample_admin', provider='codex', started_at=f'2026-09-08T00:{index:02d}:00Z')
    store.bind_execution_provider_session(
        execution_id, provider_session_ref=session['provider_session_ref'],
    )
    ids = []
    for kind, text in [('input', question or f'question {index}'), ('model', answer or f'answer {index}')]:
        ids.append(store.put_segment(
            segment_type=kind, content=text, execution_id=execution_id,
            created_by_agent_id=record['resident_id'], metadata={'role': 'user' if kind == 'input' else 'assistant',
                **({'message': final_message} if kind == 'model' and final_message else {})},
        ))
    store.append_agent_segments(record['resident_id'], ids, actor_ref='sample_admin')
    store.finish_execution(execution_id, status='completed', provider_turn_id=turn_id)
    return session, ids, turn_id


def _trace_refs(child):
    return [{"segment_id": s["segment_id"], "provider_turn_id": s.get("provider_turn_id", "")}
            for s in get_agent_data_store().agent_context_snapshot(child["resident_id"])["segments"]]


def _accept_child_context(child):
    store = get_agent_data_store()
    if not resident_backend.record_session_id(child):
        register_session(child, '01a00000-0000-7000-8000-' + child['resident_id'][-12:], backend_route_id='zero')
    session = resident_backend.session_record(child)
    store.record_context_received(child["resident_id"], session["provider_session_ref"],
                                  [ref["segment_id"] for ref in _trace_refs(child)], actor_ref="sample_admin")
    identity = 'execution-accepted-' + child['resident_id']
    store.begin_execution(execution_id=identity, agent_id=child['resident_id'], actor_ref='sample_admin', provider='codex', started_at='2026-10-10T00:00:00Z')
    store.bind_execution_provider_session(identity, provider_session_ref=session['provider_session_ref'])
    store.finish_execution(identity, status='completed', provider_turn_id='accepted-turn')
