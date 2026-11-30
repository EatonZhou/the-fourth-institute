"""Shared test fixtures for kimi code client."""

from __future__ import annotations
from collections import deque
from pathlib import Path
from management_portal.execution.providers.kimi_code_client import KimiCodeClient


def live_answer(text):
    return [
        {"type": "turn.started", "payload": {"agentId": "main", "turnId": 1}},
        {"type": "assistant.delta", "payload": {"agentId": "main", "turnId": 1, "delta": text}},
        {"type": "turn.ended", "payload": {"agentId": "main", "turnId": 1, "reason": "completed"}},
    ]


def _snapshot(
    *,
    seq: int,
    busy: bool,
    reason: str = "",
    messages: list[dict] | None = None,
    approvals: list[dict] | None = None,
    assistant_text: str = "working",
    thinking_text: str = "",
    running_tools: list[dict] | None = None,
    subagents: list[dict] | None = None,
) -> dict:
    return {
        "as_of_seq": seq,
        "session": {
            "busy": busy,
            "last_turn_reason": reason,
            "usage": {},
        },
        "messages": {"items": messages or [], "has_more": False},
        "in_flight_turn": {
            "assistant_text": assistant_text,
            "thinking_text": thinking_text,
            "running_tools": running_tools or [],
        }
        if busy
        else None,
        "subagents": subagents or [],
        "pending_approvals": approvals or [],
        "pending_questions": [],
    }


class ScriptedKimiCodeClient(KimiCodeClient):
    def __init__(
        self,
        snapshots: list[object],
        events_root: Path,
        persisted_messages: list[dict] | None = None,
    ) -> None:
        super().__init__("http://127.0.0.1:1/api/v1", poll_seconds=0.2, events_root=events_root)
        self.snapshots = deque(snapshots)
        self.persisted_messages = persisted_messages or []
        self.requests: list[tuple[str, str, dict | None]] = []

    def _open_event_stream(self, session_id):
        self.requests.append(("SUBSCRIBE", session_id, None))
        frames = list(getattr(self, "live_frames", []))
        class Stream:
            def drain(self, observe):
                while frames:
                    observe({"session_id": session_id, "epoch": "test", **frames.pop(0)})
            def close(self):
                pass
        return Stream()

    def _request(self, method, path, payload=None, **_kwargs):
        self.requests.append((method, path, payload))
        if path.endswith("/profile"):
            return {"usage": {}}
        if path.endswith("/snapshot"):
            value = self.snapshots.popleft()
            if isinstance(value, Exception):
                raise value
            return value
        if path.endswith("/prompts"):
            return {"prompt_id": "prompt-1", "user_message_id": "user-1"}
        if path.endswith("/messages"):
            return {"items": self.persisted_messages, "has_more": False}
        if "/approvals/" in path:
            return {"resolved": True}
        if "/questions/" in path:
            return {"dismissed": True}
        raise AssertionError(f"unexpected request: {method} {path}")
