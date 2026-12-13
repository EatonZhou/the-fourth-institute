"""Shared test fixtures for resident work recovery."""

from __future__ import annotations
from management_portal.execution.providers import egress as provider_egress
from management_portal.society_service.resident import backend as resident_backend, conversation_stream as resident_conversation_stream, execution_work as resident_execution_work
from tests.support.resident_mailbox_requeue_test_support import _record, _round
from management_portal.society_service.resident import input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain


def _failed(team, monkeypatch, error="connection error"):
    resident_id = team.target["resident_id"]
    message_id, _ = _round(resident_id, state="failed")
    repository = resident_conversation_stream.get_repository()
    repository.set_input_state(resident_id, message_id, "failed", error={"message": error})
    record = _record(resident_id)
    record["last_error"] = error
    resident_execution_work.clear(record)
    resident_record_domain.save_resident_record(record)
    resident_input_queue_domain.commit_resident_intake_state(record, "open")
    monkeypatch.setattr(resident_backend, "session_record", lambda _r: {})
    monkeypatch.setattr(provider_egress, "provider_network_state", lambda *_args: "allowed")
    return resident_id, message_id


def run_input_recovery(resident_id, message_id):
    """Run one input's recovery task as the background task runner does; 1 when it put the failed input back."""
    from management_portal.society_service.resident import work_recovery
    repository = resident_conversation_stream.get_repository()
    before = repository.input_state(resident_id, message_id).get("state")
    work_recovery.run_recovery("", {"key": [resident_id, message_id]})
    return int(before == "failed" and repository.input_state(resident_id, message_id).get("state") != "failed")


def _account(provider, route, remaining, **quota):
    return {"account_id": provider + "_" + route, "provider": provider, "backend_route_id": route, "kind": "subscription_login", "login_state": "logged_in",
            "selection_catalog": {"fresh": True, "default_model": "default", "models": ["default"]},
            "quota_reserve": {"status": "available", "fresh": True, "remaining": remaining,
                              "used_up": type(remaining) in (int, float) and remaining <= 0,
                              "windows": [{"window": "seven_day", "remaining_percent": remaining}], **quota}}
