"""Shared test fixtures for scheduler lock free admission."""

import threading
import time


CAPABILITIES = ["agent_session:codex", "chat_completion"]


class PausedClaim:
    """Run worker-a's claim in a thread and hold it inside ``component.method`` until released."""

    def __init__(self, scheduler, monkeypatch, component, method):
        self.entered = threading.Event()
        self.release = threading.Event()
        self.result = {}
        owner = getattr(scheduler, component)
        original = getattr(owner, method)

        def pause(*args, **kwargs):
            value = original(*args, **kwargs)
            if threading.current_thread() is self.thread:
                self.entered.set()
                assert self.release.wait(10)
            return value

        monkeypatch.setattr(owner, method, pause)
        self.thread = threading.Thread(
            target=lambda: self.result.update(scheduler.claim(worker_id="worker-a", capabilities=CAPABILITIES)),
            daemon=True,
        )

    def __enter__(self):
        self.thread.start()
        assert self.entered.wait(10), "worker-a must reach the paused step"
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.thread.join(10)


def claim_within(scheduler, seconds, worker_id="worker-b"):
    result = {}
    thread = threading.Thread(
        target=lambda: result.update(scheduler.claim(worker_id=worker_id, capabilities=CAPABILITIES)),
        daemon=True,
    )
    started = time.monotonic()
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), "the claim waited for another Worker's claim"
    return result, time.monotonic() - started
