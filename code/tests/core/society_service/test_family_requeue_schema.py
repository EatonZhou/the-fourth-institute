"""A queued Family request considers routing failures from its latest reopen onward.

:module: lineage.family
:design: decision_b77fde81e7a0
"""
from datetime import datetime, timedelta

from management_portal.society_service.family import recovery as family_recovery; from management_portal.society_service.graph import paths as trigger_paths
from tests.support.family_test_support import set_role
from tests.support.family_reassign_test_support import delivery_resident, family, future_creation_store  # noqa: F401
from tests.support.family_recovery_test_support import _record
from tests.support.family_route_restore_test_support import _requeue, failed_route  # noqa: F401


def test_requeue_time_bounds_routing_failures(family, failed_route, monkeypatch):
    message_id, repository = failed_route
    facade = _record(family)
    router_id = family["steward"]
    set_role(router_id, family_id=facade["family"]["family_id"], role="router")
    _requeue(family, message_id).raise_for_error()
    state = repository.input_state(family["facade"], message_id)
    assert state["state"] == "queued"
    reopened_at = datetime.fromisoformat(state["updated_at"])

    attempt = {
        "occurred_at": (reopened_at - timedelta(microseconds=1)).isoformat(),
        "status": "failed",
        "failures": [{"node_id": router_id, "result": {"error": "router failed"}}],
    }

    def latest_attempts(lineage_id, facade_id, message_ids):
        assert (lineage_id, facade_id, message_ids) == (facade["lineage_id"], family["facade"], [message_id])
        return {message_id: attempt}

    monkeypatch.setattr(trigger_paths, "latest_family_attempts", latest_attempts)
    assert repository.routing_retry_at(family["facade"], message_id) == state["updated_at"]
    assert family_recovery.request_status(facade, message_id)["state"] == "routing"

    attempt["occurred_at"] = reopened_at.isoformat()
    assert family_recovery.request_status(facade, message_id) == {
        "state": "failed", "error": "router failed", "attempt_at": reopened_at.isoformat(),
    }
