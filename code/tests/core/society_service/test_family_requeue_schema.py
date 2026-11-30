"""A queued Family request considers routing failures from its latest reopen onward.

:module: lineage.family
:design: decision_b77fde81e7a0
"""
from datetime import datetime, timedelta

import pytest

from management_portal.society_service.family import recovery as family_recovery; from management_portal.society_service.graph import paths as trigger_paths
from tests.support.family_test_support import set_role
from tests.support.family_reassign_test_support import delivery_resident, family, future_creation_store  # noqa: F401
from tests.support.family_recovery_test_support import _record
from tests.support.family_route_restore_test_support import _requeue, failed_route  # noqa: F401


@pytest.mark.parametrize("payload_type", ["text", "jsonb"])
def test_requeue_time_bounds_routing_failures(payload_type, family, failed_route, monkeypatch):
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

    def find_attempts(lineage_id, query):
        if query.get("message_id") == message_id and lineage_id == facade["lineage_id"]:
            return [attempt]
        return []

    monkeypatch.setattr(trigger_paths, "find_event_paths", find_attempts)
    database = family_recovery.get_lineage_data_store().database
    # The owner reads through this connection. Roll back the schema change after each case.
    with database.read() as connection, connection.raw.transaction(force_rollback=True):
        connection.execute(
            f"ALTER TABLE conversation_events ALTER COLUMN payload_json TYPE {payload_type} "
            f"USING payload_json::{payload_type}"
        )
        assert repository.routing_retry_at(family["facade"], message_id) == state["updated_at"]
        assert family_recovery.request_status(facade, message_id)["state"] == "routing"

        attempt["occurred_at"] = reopened_at.isoformat()
        assert family_recovery.request_status(facade, message_id) == {
            "state": "failed", "error": "router failed", "attempt_at": reopened_at.isoformat(),
        }
