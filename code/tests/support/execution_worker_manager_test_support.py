"""Shared test fixtures for execution worker manager."""

from __future__ import annotations
from pathlib import Path
from types import SimpleNamespace
import pytest
from management_portal.execution import worker_manager
from management_portal.execution.worker_manager import WorkerProcess


class FakeProcess:
    def __init__(self, pid: int, returncode=None) -> None:
        self.pid = pid
        self.terminated = False
        self.killed = False
        self.returncode = returncode
        self.tree_stopped = False

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture(autouse=True)
def process_boundaries(monkeypatch):
    # Synthetic PIDs must never reach the OS. Preserve the scheduling and
    # handover contracts while mocking only the process/RPC capabilities.
    def stop_tree(process, **kwargs):
        assert isinstance(process, FakeProcess)
        process.tree_stopped = True
        if process.returncode is None:
            process.returncode = -9
    monkeypatch.setattr(worker_manager.process_runtime, "terminate_process_tree", stop_tree)
    monkeypatch.setattr(worker_manager, "ExecutionServiceClient", lambda **kw: SimpleNamespace(request=lambda *args: {}))


def _worker(tmp_path: Path, name: str, pid: int) -> WorkerProcess:
    return WorkerProcess(
        process=FakeProcess(pid),  # type: ignore[arg-type]
        worker_id=name,
        build_id=name,
        health_path=tmp_path / f"{name}.json",
        started_at=1.0,
    )
