"""Shared test fixtures for codex quota reserve."""

import time
import pytest
from management_portal.execution.providers.codex.quota import quota_sample
from management_portal.execution.contracts import ExecutionRequest, SessionOptions
from management_portal.execution.scheduler.service import Scheduler


def sample(used, secondary=None):
    return quota_sample({"rateLimits": {"primary": {"usedPercent": used, "resetsAt": 1}, "secondary": secondary}}, observed_at=time.time())


@pytest.fixture
def scheduler(tmp_path):
    result = Scheduler(quota_reserve_enabled=True, capacity_limits={"codex:one": 8, "codex:two": 8}, dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    with result.changes.connect() as connection:
        # Quota overrides are Resident-owned policies (society.residents); the
        # isolated database starts without Residents.
        connection.execute('UPDATE capacity_settings SET quota=NULL,quota_credits=NULL,quota_threshold=NULL')
        connection.commit()
    result.register_worker(worker_id="quota-worker", build_id="test", capabilities=["agent_session:codex"])
    return result


def submit(scheduler, *, account="one", human=False, operation="turn", binding_id="", context_source_binding_id="", metadata=None):
    session = SessionOptions(
        mode="persistent" if binding_id else "stateless", binding_id=binding_id,
        backend_route_id=account, context_source_binding_id=context_source_binding_id,
    )
    request = ExecutionRequest.new(actor="alice", prompt="test", service_type="agent_session", provider="codex", operation=operation, session=session, metadata=metadata or {"human_initiated": human})
    scheduler.submit(request)
    return request


def claim(scheduler):
    return scheduler.claim(worker_id="quota-worker", capabilities=["agent_session:codex"])
