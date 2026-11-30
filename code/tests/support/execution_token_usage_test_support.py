"""Shared test fixtures for execution token usage."""

from __future__ import annotations
from management_portal.execution.scheduler.service import Scheduler


WORKER_ID = "dev:usage-worker"


def _scheduler() -> Scheduler:
    scheduler = Scheduler(
        dispatch_interval_min_seconds=0,
        dispatch_interval_max_seconds=0,
    )
    scheduler.register_worker(
        worker_id=WORKER_ID,
        build_id="test",
        capabilities=["agent_session:codex", "chat_completion"],
    )
    return scheduler
