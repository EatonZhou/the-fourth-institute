"""Resident continuation reservations and input-scoped recovery budgets."""
from dataclasses import replace

import pytest

from management_portal.execution import continuation_policy
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.society_service.resident import turn_continuation as continuation


def initial_request():
    return ExecutionRequest.new(actor="sample_admin", agent_id="resident-one", provider="codex",
                                service_type="agent_session", operation="turn", prompt="original",
                                session=SessionOptions(mode="persistent", binding_id="resident:one"))


def facts(reason="provider_system_error", received=True, successor=""):
    return dict(reason=reason, input_received=received, successor_turn_id=successor, can_continue=True)


@pytest.mark.parametrize("received,prompt", [(True, "continue"), (False, "original")])
def test_continuation_preserves_request_and_reconnect_budget(received, prompt):
    original = replace(initial_request(), metadata={"resident_carried_infos": ["info-1"],
                                                   "fork_context_input": {"prompt": "original"}})
    result = continuation.execution_port.successor_request(original, facts(received=received))
    for field in ("resident_carried_infos", "fork_context_input"):
        assert result.metadata.get(field) == (None if received else original.metadata[field])
    assert result.prompt == prompt and result.session == original.session
    assert result.execution_id != original.execution_id
    assert result == continuation.execution_port.successor_request(original, facts(received=received))
    reloaded = ExecutionRequest.from_payload(result.to_payload())
    assert reloaded.metadata["execution_continuation"]["predecessor_execution_id"] == original.execution_id
    assert continuation.execution_port.successor_request(reloaded, facts()) is None


def test_adopt_provider_turn_does_not_consume_harness_retry():
    original = initial_request()
    adopted = continuation.execution_port.successor_request(original, facts("provider_successor", successor="turn-2"))
    assert adopted.runtime_options["execution_continuation"]["successor_turn_id"] == "turn-2"
    assert continuation.execution_port.successor_request(adopted, facts("provider_successor", successor="turn-2")) is None
    assert continuation.execution_port.successor_request(adopted, facts())
    assert not continuation.execution_port.successor_request(replace(original, session=SessionOptions()), facts())


def test_egress_timeout_and_stop(monkeypatch):
    monkeypatch.setattr(continuation.execution_port, "continuation_readiness", continuation_policy.continuation_readiness)
    monkeypatch.setattr(continuation_policy.AGENT_PROVIDERS["codex"].runtime_adapter().__class__,
                        "continuation_process_ready", lambda self, route: True)
    decision = {**facts("egress_blocked"), "upstream": "anthropic"}
    monkeypatch.setattr(continuation_policy, "egress_state", lambda upstream: "blocked")
    assert not continuation.wait_until_ready(initial_request(), decision, 0, lambda: True, continuation.time.time)
    monkeypatch.setattr(continuation_policy, "egress_state", lambda upstream: "allowed")
    assert continuation.wait_until_ready(initial_request(), decision, continuation.time.time(), lambda: True, continuation.time.time)
    assert not continuation.wait_until_ready(initial_request(), decision, continuation.time.time(), lambda: False, continuation.time.time)


@pytest.mark.usefixtures("registered_execution_defaults")
@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_reserved_chain_survives_reconnect_and_stop(tmp_path, request, monkeypatch, provider):
    from management_portal.execution.scheduler.service import Scheduler
    from management_portal.execution.turn_continuation import ProviderTurnEnded
    from management_portal.execution.worker import _failed_result
    from tests.support.conversation_projection_authority_test_support import RESIDENT, _repository

    repository = _repository(tmp_path)
    store = repository.state_store
    accounts = None
    if provider == "antigravity":
        store.database.write(lambda c: c.execute(
            "UPDATE residents SET backend=%s WHERE resident_id=%s", (provider, RESIDENT)))
        from management_portal.execution.accounts import registrations
        from management_portal.execution.accounts.adapters import AntigravityAccounts
        from management_portal.execution.accounts.accounts import ExecutionAccounts
        with monkeypatch.context() as patch:
            patch.setattr(registrations, "registrations", lambda _: [{
                "account_id": "antigravity_zero", "route_id": "zero", "kind": "subscription_login",
                "config": {}, "max_concurrency": 4}])
            accounts = ExecutionAccounts((AntigravityAccounts(),))
    scheduler = Scheduler(quota_reserve_enabled=False, accounts=accounts)
    request.addfinalizer(scheduler.changes.stop_waits)
    first = replace(initial_request(), agent_id=RESIDENT, provider=provider,
                    metadata={"business_type": "resident", "user_message_id": "message-one"},
                    session=SessionOptions(mode="persistent", binding_id="resident:" + RESIDENT, backend_route_id="zero"))
    job = dict(actor=first.actor, execution_id=first.execution_id, user_message_id="message-one",
               submitted_at="2026-10-11T00:00:00Z", execution_request=first.to_payload(), continuation_id="observer")
    store.put_resident_execution_record(RESIDENT, job)
    scheduler.submit(first)
    caps = ["agent_session:" + provider]
    scheduler.register_worker(worker_id="worker", build_id="test", capabilities=caps)
    claim = scheduler.claim(worker_id="worker", capabilities=caps)
    owner = {"worker_id": "worker", "claim_token": claim["claim_token"]}
    scheduler.start(first.execution_id, **owner)
    ended = ProviderTurnEnded("missing_final_response", input_received=True)
    if provider == "antigravity":
        ended = ProviderTurnEnded("antigravity_bad_request", input_received=True,
                                  tools_started=True, continuation_key="native")
    scheduler.finish(_failed_result(first.execution_id, ended), **owner)

    second = continuation.execution_port.successor_request(first, ended.error_details)
    from contextlib import nullcontext
    from management_portal.society_service.resident.domain_common import ResidentExecutionFailed, ResidentTurnCancelled

    monkeypatch.setattr(continuation.execution_work, "read_control", store.resident_execution_control)
    monkeypatch.setattr(continuation.execution_work, "read", lambda record: store.resident_execution_record(RESIDENT))
    monkeypatch.setattr(continuation.execution_work, "write", lambda record, job: store.put_resident_execution_record(RESIDENT, job))
    monkeypatch.setattr(continuation.record_domain, "find_resident", lambda resident: {"resident_id": resident})
    monkeypatch.setattr(continuation.record_domain, "state_lock", lambda resident: nullcontext())
    from tests.support.execution_layer_test_support import bind_test_execution_owner
    bind_test_execution_owner(tmp_path, monkeypatch, request)
    adapter = continuation_policy.AGENT_PROVIDERS[provider].runtime_adapter()
    monkeypatch.setattr(type(adapter), "continuation_process_ready", lambda self, route: True)
    monkeypatch.setattr(continuation.recovery_tasks, "get_lineage_data_store", lambda: store)

    failure = ResidentExecutionFailed({"result": {"error_code": ended.error_code,
                                                "error_details": ended.error_details}}, "turn ended")
    assert continuation.advance(RESIDENT, "observer", job, failure)
    recovered = store.resident_execution_record(RESIDENT)
    assert ExecutionRequest.from_payload(recovered["execution_request"]) == second
    if provider == "antigravity":
        entry = continuation.recovery_status.recovery_entry({"resident_id": RESIDENT}, "message-one")
        assert entry["attempts"] == 1 and entry["bad_request_continued"]
    assert repository.agent_data.operation_record("execution_continuation:" + second.execution_id)["reason"] == ended.error_details["reason"]
    # Dispatch after recovery verifies the exact relation already reserved by Society.
    scheduler.submit(ExecutionRequest.from_payload(recovered["execution_request"]))
    assert repository.agent_data.execution(second.execution_id)["status"] == "queued"
    assert store.request_resident_execution_stop(RESIDENT, second.execution_id, "message-one", first.actor, "2026-10-11T00:00:03Z")
    with pytest.raises(ResidentTurnCancelled):
        continuation.advance(RESIDENT, "observer", recovered, failure)


def test_process_restart_wait_uses_persisted_deadline(monkeypatch):
    monkeypatch.setattr(continuation.time, "time", lambda: 600)
    monkeypatch.setattr(continuation.execution_port, "continuation_readiness",
                        lambda *a, **kw: {"state": "waiting_process", "delay": 5, "timeout": 540})
    assert not continuation.wait_until_ready(initial_request(), facts(), 0, lambda: True, lambda: 1)


def test_harness_disabled_and_egress_limit():
    original = initial_request()
    settings = {"features": {"provider_error_continue": {"enabled": False}}}
    assert continuation.execution_port.successor_request(replace(original, runtime_options={"agent_harness": settings}), facts()) is None
    current = original
    for _ in range(continuation_policy.EGRESS_BLOCK_CONTINUE_ATTEMPTS):
        current = continuation.execution_port.successor_request(current, facts("egress_blocked"))
        assert current
    assert continuation.execution_port.successor_request(current, facts("egress_unreachable")) is None
    assert continuation.execution_port.successor_request(current, facts("provider_system_error"))


def test_stale_waiter_cannot_bind_to_successor_of_same_input():
    from management_portal.society_service.resident.execution_engine_domain import _execution_matches_input

    current = {"execution_id": "new", "user_message_id": "original",
               "execution_continuation": {"predecessor_execution_id": "old"}}
    assert not _execution_matches_input(current, "old", "original")
    assert _execution_matches_input(current, "new", "original")



def test_antigravity_continues_only_confirmed_partial_work_once():
    first = replace(initial_request(), provider="antigravity",
                    session=SessionOptions(mode="persistent", binding_id="resident:resident-one", backend_route_id="one"),
                    metadata={"business_type": "resident", "user_message_id": "msg-one", "resident_carried_infos": ["info"]},
                    runtime_options={"model": "gemini-test"})
    evidence = {**facts("antigravity_bad_request"), "tools_started": True, "continuation_key": "native"}
    successor = continuation_policy.successor_request
    second = successor(first, evidence)
    assert second.session == first.session and second.runtime_options["model"] == "gemini-test"
    assert "核对" in second.prompt and "不要重复" in second.prompt and first.prompt not in second.prompt
    assert second.metadata["user_message_id"] == "msg-one" and "resident_carried_infos" not in second.metadata
    assert successor(second, evidence) is None and successor(second, facts()) is None
    for change in ({"tools_started": False}, {"input_received": False}, {"continuation_key": ""}):
        assert successor(first, {**evidence, **change}) is None
    assert successor(replace(first, provider="codex"), evidence) is None
    assert successor(replace(first, session=SessionOptions(binding_id="isolated")), evidence) is None
    settings = {"features": {"provider_error_continue": {"enabled": False}}}
    assert successor(replace(first, runtime_options={"agent_harness": settings}), evidence) is None
