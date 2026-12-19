"""Provider turn-end evidence and admission of its successor.

:module: execution.service
"""
from dataclasses import replace

import pytest

from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.continuation_policy import successor_request
from management_portal.execution.scheduler.service import Scheduler
from management_portal.execution.turn_continuation import ProviderTurnEnded
from management_portal.execution.worker import _failed_result


@pytest.mark.usefixtures("registered_execution_defaults")
def test_codex_resident_missing_answer_recovers_without_reissuing_work():
    first = ExecutionRequest.new(
        actor="sample_admin", agent_id="resident_aaaaaaaaaaaa", prompt="领取批次",
        service_type="agent_session", provider="codex", operation="turn",
        session=SessionOptions(mode="persistent", backend_route_id="zero", binding_id="resident:resident_aaaaaaaaaaaa"),
        metadata={"business_type": "resident", "user_message_id": "original"},
    )
    facts = ProviderTurnEnded("missing_final_response", input_received=True).error_details
    second = successor_request(first, facts)
    assert "沿用已有工具结果" in second.prompt and "不调用消息投递工具" in second.prompt
    assert first.prompt not in second.prompt and second.metadata["user_message_id"] == "original"
    third = successor_request(second, facts)
    assert third.prompt == second.prompt and successor_request(third, facts) is None
    assert successor_request(first, {**facts, "input_received": False}).prompt == first.prompt
    assert successor_request(first, {**facts, "reason": "turn_interrupted"}).prompt == "continue"
    assert successor_request(first, {**facts, "successor_turn_id": "native"}).prompt == "continue"


@pytest.mark.usefixtures("registered_execution_defaults")
def test_failed_turn_and_successor_have_separate_durable_receipts(request):
    queue = Scheduler(quota_reserve_enabled=False)
    request.addfinalizer(queue.changes.stop_waits)
    store = get_agent_data_store()
    first = ExecutionRequest.new(actor="sample_admin", agent_id="resident_aaaaaaaaaaaa", prompt="first",
                                 service_type="agent_session", provider="codex", operation="turn",
                                 session=SessionOptions(backend_route_id="zero"))
    first = replace(first, runtime_options={"model":"fixture-model","reasoning_effort":"high"})
    queue.submit(first)
    caps = ["agent_session:codex"]
    queue.register_worker(worker_id="worker", build_id="test", capabilities=caps)
    claim = queue.claim(worker_id="worker", capabilities=caps)
    owner = {"worker_id": "worker", "claim_token": claim["claim_token"]}
    queue.start(first.execution_id, **owner)
    error = ProviderTurnEnded("missing_final_response", input_received=True, successor_turn_id="next")
    queue.finish(_failed_result(first.execution_id, error), **owner)
    record = store.execution(first.execution_id)
    assert (record["model"],record["reasoning_effort"],record["error"]) == ("fixture-model","high",str(error))
    facts = store.operation_record("provider_turn_ended:" + first.execution_id)
    assert facts == error.error_details
    continuation = {**facts, "predecessor_execution_id": first.execution_id}
    second = ExecutionRequest.new(
        actor=first.actor, agent_id=first.agent_id, prompt="continue", operation="turn",
        service_type=first.service_type, provider=first.provider, session=first.session,
        metadata={"execution_continuation": continuation},
    )
    with pytest.raises(ValueError, match="turn-end evidence"):
        queue.submit(replace(second, metadata={"execution_continuation": {**continuation, "input_received": False}}))
    queue.submit(second)
    queue.submit(second)
    assert store.operation_record("execution_continuation:" + second.execution_id) == {
        **continuation, "execution_id": second.execution_id}
    assert store.execution(first.execution_id)["status"] == "failed"
    assert store.execution(second.execution_id)["status"] == "queued"


@pytest.mark.parametrize("adopt", [False, True])
def test_bound_successor_records_only_actual_harness_inputs(adopt):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from management_portal.execution.runtime import _ExecutionAttempt
    from management_portal.execution.recovery_messages import RECOVERY_INPUT_EVENT

    attempt = object.__new__(_ExecutionAttempt)
    attempt._runtime = Mock()
    attempt.context = Mock(accepted_at="2026-12-01T01:02:03Z")
    attempt.request = SimpleNamespace(execution_id="execution-next", provider="codex", prompt="continue",
        input_media=(), metadata={"execution_continuation": {"reason": "missing_final_response",
            "successor_turn_id": "turn-next" if adopt else "", "input_received": True}})
    for _ in range(2):
        attempt.emit("provider_input_bound", {"turn_id": "turn-next"})
    markers = [c.args[1] for c in attempt.context.emit.call_args_list if c.args[0] == RECOVERY_INPUT_EVENT]
    if adopt:
        assert markers == []
    else:
        assert len(markers) == 2 and markers[0] == markers[1]
        assert markers[0]["prompt"] == "continue" and markers[0]["input_delivery"] == "continued"


def test_adopted_projection_records_only_the_named_turn_without_an_input():
    from management_portal.execution.agent_data.data_projection import AgentDataProjector
    from tests.support.agent_data_projection_test_support import _turn_request, _runtime_session, _invocation

    request = replace(_turn_request("resident_aaaaaaaaaaaa"), metadata={
        "execution_continuation": {"successor_turn_id": "adopted"},
    })
    session = _runtime_session(request, "existing-session")
    projector = AgentDataProjector()
    projector.begin(request, session)
    projector.observe_invocation(request.execution_id, _invocation(request, session))
    projector.observe(provider=request.provider, execution_id=request.execution_id,
                      backend_route_id="zero", backend_session_id="existing-session",
                      event={"method": "item/completed", "params": {"turnId": "another",
                             "item": {"id": "foreign", "type": "agentMessage", "text": "foreign reply"}}})
    with pytest.raises(ValueError, match="different Provider turn"):
        projector.complete(execution_id=request.execution_id, backend_session_id="existing-session",
                           backend_route_id="zero", turn_id="another")
    with projector.store.database.readonly_snapshot() as connection:
        assert not connection.execute("SELECT segment_id FROM segments WHERE execution_id=%s",
                                      (request.execution_id,)).fetchall()


def test_successor_provider_input_attributes_continue_to_harness():
    from management_portal.execution.agent_data.data_projection import AgentDataProjector
    from management_portal.execution.agent_data.data_store import stable_segment_id
    from tests.support.agent_data_projection_test_support import _turn_request, _runtime_session

    request = replace(_turn_request("resident_aaaaaaaaaaaa"), prompt="continue",
                      metadata={"execution_continuation": {"input_received": True}})
    projector = AgentDataProjector()
    projector.begin(request, _runtime_session(request, "same-thread"))
    segment = projector.store.segment(stable_segment_id("execution-input", request.execution_id))
    assert segment["metadata"]["author"] == "agent_harness"
    assert segment["content"] == "continue"
