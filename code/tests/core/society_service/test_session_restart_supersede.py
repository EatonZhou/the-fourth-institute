"""RestartSession: a new restart replaces an unfinished one (decision_d19b9909a674).

:module: resident.session
:importance: P1
:aspects: functional, behavior
:design: decision_d19b9909a674
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from management_portal.society_service.resident import domain as resident_domain, record_domain as resident_record_domain, restart_domain as resident_restart_domain
from management_portal.society_service.domain_ports import execution_port
from tests.support.session_restart_test_support import ExecutionStub, _restart_domain


def test_a_new_restart_replaces_an_unfinished_one(monkeypatch, isolated_portal_case) -> None:
    """新的 RestartSession 直接取代尚未完成的重启

    Resident 已有未完成的重启时，新的重启取消它（记为 superseded）、等待其生命周期操作结束后按新参数重新开始；不再以 session_restart_in_progress 拒绝。
    """
    with isolated_portal_case():
        record, operations, saved = _restart_domain(monkeypatch)
        from management_portal.execution.contracts import ExecutionRequest
        request = ExecutionRequest.new(actor="alice", provider="codex", service_type="agent_session",
                                       operation="turn", prompt="preserve context")
        first = {"status": "accepted", "restart_id": "prior_restart", "execution_id": request.execution_id,
                 "target": {"provider": "codex", "account_id": "zero"},
                 "intent": {"target_account": "zero"}}
        record["session_restart"] = first
        queued = {"first": True}
        monkeypatch.setattr(
            resident_record_domain, "lifecycle_operations",
            lambda: SimpleNamespace(pending=lambda *_: queued["first"]),
        )
        cancelled: list[str] = []
        monkeypatch.setattr(execution_port, "service", lambda: ExecutionStub(
            cancel=lambda execution_id, **_kwargs: cancelled.append(execution_id) or {
                "status": "cancelled", "result": {"status": "cancelled"}},
            resume=lambda *_args, **_kwargs: {"status": "cancelled", "result": {"status": "cancelled"}},
        ))

        def coordinator_tick(_seconds):
            assert record["session_restart"]["status"] == "cancelling"
            assert cancelled == [first["execution_id"]]
            resident_restart_domain.resume_resident_session_restart({
                "resident_id": record["resident_id"], "request": request.to_payload(), "state": first,
                "intake_transition_id": "", "prepared_binding_id": "prior_candidate",
            })
            queued["first"] = False

        monkeypatch.setattr("time.sleep", coordinator_tick)

        # This explicit restart uses the current account and prepares a session.
        second = resident_domain.restart_resident_session(
            record["resident_id"], "alice",
            {"target_provider": "codex", "target_account": "one", "context_strategy": "preserve"},
        )

        assert second["status"] == "completed"
        assert second["restart_id"] != first["restart_id"]
        assert second["context_strategy"] == "preserve"
        assert cancelled == [first["execution_id"]]
        ended = [value["session_restart"] for value in saved
                 if (value.get("session_restart") or {}).get("restart_id") == first["restart_id"]]
        assert ended[-1]["status"] == "cancelled"
        assert ended[-1]["cancelled_reason"] == "superseded"
        assert record["session_restart"]["restart_id"] == second["restart_id"]
        assert not operations and second["configuration_only"]


def test_the_same_restart_repeated_returns_the_unfinished_one(monkeypatch, isolated_portal_case) -> None:
    """参数相同的 RestartSession 返回尚未完成的同一次重启

    未完成的重启与新调用参数相同时返回原重启，不新建操作。

    :importance: P2
    """
    with isolated_portal_case():
        record, operations, _saved = _restart_domain(monkeypatch)
        body = {"target_provider": "codex", "target_account": "one", "context_strategy": "preserve"}
        binding = resident_restart_domain.resident_backend.session_record(record)
        source = resident_restart_domain._session_restart_source(record, binding)
        first = {"status": "accepted", "restart_id": "prior_restart", "intent": {
            "operation": "restart", "target_provider": "codex", "target_account": "one",
            "context_strategy": "preserve", "source_generation": source["generation"],
            "active_execution_policy": "wait", "resume_failed_input": False,
        }}
        record["session_restart"] = first
        monkeypatch.setattr(
            resident_record_domain, "lifecycle_operations",
            lambda: SimpleNamespace(pending=lambda *_: True, enqueue=lambda *_: pytest.fail("no new operation")),
        )
        again = resident_domain.restart_resident_session(record["resident_id"], "alice", dict(body))
        assert again == first
        assert not operations
