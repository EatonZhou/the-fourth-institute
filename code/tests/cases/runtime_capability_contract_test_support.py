"""Shared test fixtures for runtime capability contract."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class _Request:
    runtime_options: dict


@dataclass(frozen=True)
class _Session:
    # BackendInvocation always carries its RuntimeSession; Kimi reads the
    # session's route to validate the model against that route's catalog.
    backend_route_id: str = ""


@dataclass(frozen=True)
class _Invocation:
    request: _Request
    session: _Session = field(default_factory=_Session)
