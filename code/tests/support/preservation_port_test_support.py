"""Shared test fixtures for preservation port."""



def source(store):
    agent = "resident_aaaaaaaaaaaa"
    store.ensure_agent(agent, actor_ref="alice")
    sid = store.put_segment(segment_type="input", content="keep original")
    store.append_agent_segments(agent, [sid], actor_ref="alice")
    session = store.ensure_provider_session(provider="codex", backend_route_id="zero",
        backend_session_id="thread", agent_id=agent, actor_ref="alice")
    binding = store.bind_provider_session("resident:" + agent, session["provider_session_ref"])
    return agent, binding
