"""Shared test fixtures for session transcript from trace."""

from __future__ import annotations
from management_portal.execution.agent_data.data_store import AgentDataStore


AGENT = "resident_trace_transcript"


def _session(store: AgentDataStore, backend_session_id: str, agent_id: str = AGENT, **source: str) -> str:
    return store.ensure_provider_session(
        provider="codex", backend_route_id="zero", backend_session_id=backend_session_id,
        agent_id=agent_id, actor_ref="sample_admin", **source,
    )["provider_session_ref"]


def _turn(store: AgentDataStore, session_ref: str, number: int, agent_id: str = AGENT) -> list[str]:
    """One turn of the session: its input and reply, in the trace and the context."""

    execution_id = f"execution-{agent_id}-{number}"
    store.begin_execution(execution_id=execution_id, agent_id=agent_id, actor_ref="sample_admin",
                          provider="codex", started_at=f"2026-10-01T00:{number:02d}:00Z")
    store.bind_execution_provider_session(execution_id, provider_session_ref=session_ref)
    ids = [
        store.put_segment(
            segment_id=f"segment-{agent_id}-{number}-{kind}", segment_type=kind, content=f"turn {number} {kind}",
            started_at=f"2026-10-01T00:{number:02d}:{second}Z", created_by_agent_id=agent_id,
            execution_id=execution_id, metadata={"role": "user" if kind == "input" else "assistant"},
        )
        for kind, second in (("input", "10"), ("model", "40"))
    ]
    store.append_agent_segments(agent_id, ids, actor_ref='sample_admin')
    store.finish_execution(execution_id, status="completed", finished_at=f"2026-10-01T00:{number:02d}:50Z",
                           provider_turn_id=f"turn-{number}")
    return ids
