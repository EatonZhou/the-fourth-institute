"""Shared test fixtures for lineage b3 regressions."""



AT = "2026-10-14T00:00:00Z"


RESIDENT = "resident_111111111111"


def complete_input(message_id):
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.execution import execution_inputs
    store = get_agent_data_store()
    store.ensure_agent(RESIDENT, actor_ref="sample_admin")
    eid = "execution-" + message_id
    store.begin_execution(execution_id=eid, agent_id=RESIDENT, actor_ref="sample_admin", provider="codex", started_at=AT)
    execution_inputs.attach(store, eid, [{"message_id": message_id, "role": "primary", "accepted_at": AT}])
    store.finish_execution(eid, status="completed", finished_at=AT)
    return eid
