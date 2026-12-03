"""Input state governs path completion across execution handoffs and continuations.

:module: platform.core
"""
import pytest

from management_portal.execution import execution_inputs, execution_lifecycle
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.society_service.resident import deferred_restart as resident_deferred_restart, execution_work as resident_execution_work
from management_portal.society_service.graph import paths as trigger_paths
from tests.support.quota_wait_restart_handoff_test_support import RID, MID, execution, resident

pytestmark = pytest.mark.usefixtures('registered_execution_defaults')


@pytest.fixture(autouse=True)
def local_agent_data(monkeypatch):
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.society_service import execution_client

    monkeypatch.setattr(execution_client, "agent_data", get_agent_data_store())


@pytest.fixture
def handoff(resident, execution):
    store, repo, operations, original, native = resident
    _, _, request, _ = execution
    lineage = store.resident_record(RID)['lineage_id']
    event = dict(id='guard-event', type='time.reached', occurred_at='2026-10-19T00:00:00Z',
                 payload={'handoff_test': 'guards'})
    path = trigger_paths.begin_event(lineage, 'source', event, cause_kind='timer', cause_id='source')
    trigger_paths.admit_resident(lineage, resident_id=RID, message_id=MID,
        trigger_path_id=path, source_wire_id='wire', event=event)
    trigger_paths.event_settled(path, 'source', event['id'])
    from management_portal.society_service.resident import restart_handoff as resident_restart_handoff
    assert resident_restart_handoff.advance(store.resident_record(RID))
    record = store.resident_record(RID)
    receipt = record['session_restart']['deferred']['handoff']
    replacement = receipt['replacement_execution_id']
    leaf = next(s['step_id'] for s in trigger_paths.get(lineage, path)['steps'] if s['kind'] == 'resident')
    return store, repo, operations, request.execution_id, replacement, lineage, path, leaf


def reserve(identity, *, resident_id=RID, actor='alice', message_id=MID):
    agent = AgentDataStore()
    with agent.database.transaction() as c:
        execution_lifecycle.reserve(c, execution_id=identity, agent_id=resident_id, actor=actor,
                                    provider='codex', created_at='2026-10-19T00:10:00Z')
        execution_inputs.attach_in(c, identity, [{'message_id': message_id, 'role': 'primary'}])


@pytest.mark.parametrize("other_resident,other_message", [(True, False), (False, True)])
def test_observation_filters_unrelated_executions(handoff, other_resident, other_message):
    _, _, _, original, _, lineage, path, _ = handoff
    reserve("execution-unrelated", resident_id="resident_other" if other_resident else RID,
            message_id="msg_other" if other_message else MID)
    observed = trigger_paths.get(lineage, path)
    assert observed["status"] == "active"
    assert [row["execution_id"] for row in observed["executions"]] == [original]


@pytest.mark.parametrize('status', ['completed', 'failed', 'cancelled'])
def test_replacement_execution_waits_for_input_outcome(handoff, status):
    store, repo, _, old, new, lineage, path, _ = handoff
    assert trigger_paths.resident_input(lineage, RID, MID)["status"] == "queued"
    resident_deferred_restart.advance(store.resident_record(RID))
    agent = AgentDataStore()
    agent.finish_execution(new, status=status)
    assert trigger_paths.get(lineage, path)["status"] == "active"
    repo.set_input_state(RID, MID, status)
    assert trigger_paths.get(lineage, path)["status"] == status
    assert trigger_paths.resident_input(lineage, RID, MID)["status"] == status
    assert agent.execution(old)["status"] == "cancelled"


def test_failed_release_rolls_back_reservation_and_reenters_same_handoff(handoff, monkeypatch):
    store, repo, operations, old, new, lineage, path, _ = handoff
    write = resident_execution_work.write

    def fail_after_reservation(record, job):
        write(record, job)
        if job["execution_id"] == new:
            raise ConnectionError("interrupted after reservation")

    with monkeypatch.context() as patch:
        patch.setattr(resident_execution_work, "write", fail_after_reservation)
        with pytest.raises(ConnectionError, match='interrupted'):
            resident_deferred_restart.advance(store.resident_record(RID))
    assert resident_execution_work.read(store.resident_record(RID))['execution_id'] == old
    with AgentDataStore().database.read() as c:
        assert c.execute('SELECT 1 FROM executions WHERE execution_id=%s', (new,)).fetchone() is None
    assert {r['execution_id'] for r in trigger_paths.get(lineage, path)['execution_links']} == {old}
    assert store.resident_record(RID)['session_restart']['deferred']
    assert repo.input_state(RID, MID)['state'] == 'queued'
    resident_deferred_restart.advance(store.resident_record(RID))
    assert resident_execution_work.read(store.resident_record(RID))['execution_id'] == new
    assert not store.resident_record(RID)['session_restart'].get('deferred')
    assert operations == []


@pytest.mark.parametrize("stop", [False, True])
def test_provider_failure_waits_for_resident_decision_then_follows_next_turn(resident, execution, stop):
    from management_portal.execution.agent_data.operations import put_operation
    from management_common.clock import utc_now_iso_millis as now

    store, repo, _, _, _ = resident
    _, _, request, _ = execution
    lineage = store.resident_record(RID)["lineage_id"]
    event = dict(id="provider-chain", type="time.reached", occurred_at=now(), payload={})
    path = trigger_paths.begin_event(lineage, "source", event, cause_kind="timer", cause_id="source")
    trigger_paths.admit_resident(lineage, resident_id=RID, message_id=MID, trigger_path_id=path,
                                 source_wire_id="wire", event=event)
    trigger_paths.event_settled(path, "source", event["id"])
    repo.set_input_state(RID, MID, "running")
    source = request.execution_id
    successor = "execution-follow-on"
    agent = AgentDataStore()
    with agent.database.transaction() as c:
        agent.finish_execution_in(c, execution_id=source, status="failed")
        put_operation(c, operation_id="provider_turn_ended:" + source, kind="provider_turn_ended",
                      agent_id=RID, created_at=now(), data={"can_continue": True})
    assert trigger_paths.get(lineage, path)["status"] == "active"
    leaf = next(s for s in trigger_paths.get(lineage, path)["steps"] if s["kind"] == "resident")
    assert leaf["status"] == "running" and not leaf["finished_at"]
    assert trigger_paths.resident_input(lineage, RID, MID)["status"] == "running"
    if stop:
        repo.set_input_state(RID, MID, "cancelled")
        assert trigger_paths.get(lineage, path)["status"] == "cancelled"
        return
    reserve(successor)
    with agent.database.transaction() as c:
        put_operation(c, operation_id="execution_continuation:" + successor, kind="execution_continuation",
                      agent_id=RID, created_at=now(), data={"execution_id": successor, "predecessor_execution_id": source})
    agent.finish_execution(successor, status="completed")
    repo.set_input_state(RID, MID, "completed")
    assert trigger_paths.get(lineage, path)["status"] == "completed"
    assert {link["execution_id"] for link in trigger_paths.get(lineage, path)["execution_links"]} == {source, successor}
