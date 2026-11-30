"""Execution checkpoint writes preserve state identity on a worker retry.

:module: execution.service
"""
import pytest

from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.prompt.agent_prompt_context import portal_system_instructions
from management_portal.execution.scheduler.service import Scheduler


@pytest.mark.usefixtures("registered_execution_defaults")
def test_checkpoint_retry_preserves_the_state_row_and_records_each_receipt():
    scheduler = Scheduler(dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    worker = "fixture:checkpoint"
    capabilities = ["agent_session:codex"]
    scheduler.register_worker(worker_id=worker, build_id="fixture", capabilities=capabilities)
    request = ExecutionRequest.new(
        actor="sample_admin", prompt="example", service_type="agent_session",
        provider="codex", operation="turn", system_instructions=portal_system_instructions("resident"),
        session=SessionOptions(mode="stateless", backend_route_id="zero"),
    )
    scheduler.submit(request)
    claim = scheduler.claim(worker_id=worker, capabilities=capabilities)
    owner = {"worker_id": worker, "claim_token": claim["claim_token"]}
    scheduler.start(request.execution_id, **owner)

    def checkpoint(value):
        payload = {"turn_id": "turn", "progress": value}
        assert scheduler.checkpoint(request.execution_id, checkpoint=payload, **owner) == payload
        with scheduler.changes.connect() as connection:
            row = connection.execute(
                "SELECT xmin::text AS version FROM executions WHERE execution_id = %s",
                (request.execution_id,),
            ).fetchone()
            return row["version"]

    first = checkpoint(1)
    assert checkpoint(1) == first
    # PostgreSQL JSON distinguishes a boolean from a number.
    assert checkpoint(True) != first
    with scheduler.changes.connect() as connection:
        events = scheduler.changes.events(connection, request.execution_id)
    assert sum(e["type"] == "checkpointed" for e in events) == 3
