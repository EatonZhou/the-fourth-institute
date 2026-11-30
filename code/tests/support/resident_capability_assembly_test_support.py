"""Shared test fixtures for resident capability assembly."""

from dataclasses import dataclass, field
from types import SimpleNamespace


@dataclass(frozen=True)
class Request:
    agent_id: str = "resident_test"
    operation: str = "turn"
    provider: str = "claude"
    execution_id: str = "execution_test"
    metadata: dict = field(default_factory=lambda: {"resident_id": "resident_test"})
    runtime_options: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Invocation:
    resident_tool_definitions: tuple = ()
    user_prompt: str = "test input"
    request: Request = field(default_factory=Request)
    harness_tools: tuple = ()
    recovery_checkpoint: dict = field(default_factory=dict)
    available_harness_tool_names: frozenset = frozenset()
    session: object = field(default_factory=lambda: SimpleNamespace(backend_session_id="old", backend_route_id="one"))
    is_new_backend_session: bool = False
    harness_capabilities: frozenset = frozenset({"portal_tools"})


class Context:
    def __init__(self):
        self.plans, self.events = [], []

    def record_capability_assembly(self, value):
        self.plans.append(value)

    def emit(self, name, details):
        self.events.append((name, details))

    def is_cancelled(self):
        return False


def invocation(tools=(), selections=(), **kwargs):
    config = {"tools": list(selections), "skills": []}
    return Invocation(request=Request(runtime_options={"runtime_settings": {"capability_config": config},
                                                     "resident_assembly": {"settings_revision": "r1"}}),
                      harness_tools=tools, **kwargs)
