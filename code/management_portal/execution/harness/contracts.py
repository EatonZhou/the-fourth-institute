"""Public feature, tool and turn contracts shared by Harness plugins."""
from __future__ import annotations

import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterator, Protocol

from management_common.canonical_json import canonical_json
from .capability_names import PORTAL_TOOLS
from .requirements import adapter_capabilities, invocation_capabilities

AGENT_HARNESS_RUNTIME_KEY = "agent_harness"
HARNESS_TIMING_BEFORE_TURN = "before_turn"
HARNESS_TIMING_AFTER_TOOL_BATCH = "after_tool_batch"
HARNESS_TIMING_BOTH = "both"
HARNESS_TIMINGS = frozenset({
    HARNESS_TIMING_BEFORE_TURN,
    HARNESS_TIMING_AFTER_TOOL_BATCH,
    HARNESS_TIMING_BOTH,
})

# Results from these sources are still inside Portal's provider-neutral loop and
# can be transformed synchronously before the next model call. Native app-server
# results never enter this contract.
PORTAL_CONTROLLED_TOOL_RESULT_SOURCES = frozenset({
    "harness",
})


@dataclass(frozen=True)
class InvocationTransformResult:
    invocation: Any
    applied: bool
    reason: str
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ContextWindowObservation:
    tokens: int
    reason: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HarnessFeatureOutcome:
    invocation: Any
    status: str
    reason: str
    metrics: dict[str, Any] = field(default_factory=dict)
    action_applied: bool | None = None


@dataclass(frozen=True)
class AgentLoopToolResult:
    """One provider tool result before it re-enters the model loop."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    source: str = "harness"


@dataclass(frozen=True)
class AgentLoopToolBatch:
    """A provider-neutral batch of tool results awaiting model consumption."""

    items: tuple[AgentLoopToolResult, ...]


@dataclass(frozen=True)
class AgentLoopToolBatchTransform:
    batch: AgentLoopToolBatch
    applied: bool
    reason: str
    metrics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentLoopToolBatchProcessor:
    """Turn-scoped hook installed by AgentHarness for provider adapters."""

    process: Callable[[AgentLoopToolBatch], AgentLoopToolBatch]
    output_bytes_cap: int = 64 * 1024


def process_tool_result(processor: AgentLoopToolBatchProcessor, item: AgentLoopToolResult) -> dict[str, Any]:
    """Run the turn hook for a single result before returning it to its provider."""
    batch = processor.process(AgentLoopToolBatch(items=(item,)))
    if not isinstance(batch, AgentLoopToolBatch) or len(batch.items) != 1 or not isinstance(batch.items[0].result, dict):
        raise TypeError("tool batch processor must preserve one result")
    return batch.items[0].result


@dataclass(frozen=True)
class AgentLoopProviderEventProcessor:
    """Turn-scoped native provider event observer and soft control queue."""

    feature_id: str
    process_event: Callable[[dict[str, Any]], None]
    next_control: Callable[[], dict[str, Any] | None]
    record_control_result: Callable[[dict[str, Any], bool, str], None]
    report: Callable[[], dict[str, Any]]


@dataclass(frozen=True)
class ProviderErrorRecoveryPolicy:
    """Harness-owned policy consumed by a Provider adapter."""

    max_continue_attempts: int = 1
    continuation_prompt: str = field(default="continue", init=False)
    # The continuation goes out this long after the error, not at once: an
    # overloaded or restarting Provider gets a moment before the next request.
    continue_delay_seconds: float = field(default=3.0, init=False)

    def __post_init__(self) -> None:
        try:
            attempts = int(self.max_continue_attempts)
        except (TypeError, ValueError):
            attempts = 1
        object.__setattr__(
            self,
            "max_continue_attempts",
            max(0, min(1, attempts)),
        )


@dataclass(frozen=True)
class HarnessTool:
    """Provider-neutral internal tool supplied by a Harness feature."""

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], str]
    expose_schema: bool = True
    # Whether a call (with these arguments) only reads.  Two identical reads
    # with the same result may then be answered once.
    read_only: bool | Callable[[dict[str, Any]], bool] = False
    # The part of a result two identical reads share, without per-call
    # identifiers; None: the whole result.
    stable_result: Callable[[str], str] | None = None
    # Selection identity is separate from the provider-facing alias.
    capability_ref: str = ""
    local_name: str = ""


def stable_json_result(*volatile_keys: str) -> Callable[[str], str]:
    """A ``stable_result`` for JSON results: the result without ``volatile_keys``."""

    def stable(text: str) -> str:
        try:
            value = json.loads(text)
        except (TypeError, ValueError):
            return text
        if not isinstance(value, dict):
            return text
        return canonical_json({key: item for key, item in value.items() if key not in volatile_keys})

    return stable


_TOOL_CALL_ID: ContextVar[str] = ContextVar("harness_tool_call_id", default="")


@contextmanager
def tool_call_scope(call_id: object) -> Iterator[None]:
    """Make the provider's tool-call ID visible to the Harness tool handler."""

    token = _TOOL_CALL_ID.set(str(call_id or "").strip())
    try:
        yield
    finally:
        _TOOL_CALL_ID.reset(token)


def current_tool_call_id() -> str:
    return _TOOL_CALL_ID.get()


def capabilities_of(invocation: Any, provider: Any = None) -> frozenset[str]:
    """The capabilities of the Adapter that runs this invocation.

    AgentHarness attaches them to the invocation when it plans the turn, so
    every feature judges the same Adapter by the same declaration.
    """

    attached = getattr(invocation, "harness_capabilities", None)
    if attached is not None:
        return frozenset(attached)
    if provider is not None:
        return adapter_capabilities(provider, invocation)
    return invocation_capabilities(invocation)


def harness_feature_config(
    invocation: Any,
    feature_id: str,
) -> dict[str, Any]:
    """Return one feature's request-local config without mutating the request."""

    request = getattr(invocation, "request", None)
    runtime_options = getattr(request, "runtime_options", None)
    runtime_options = runtime_options if isinstance(runtime_options, dict) else {}
    harness = runtime_options.get(AGENT_HARNESS_RUNTIME_KEY)
    harness = harness if isinstance(harness, dict) else {}
    features = harness.get("features")
    features = features if isinstance(features, dict) else {}
    config = features.get(str(feature_id or "").strip())
    return dict(config) if isinstance(config, dict) else {}


def harness_feature_enabled(invocation: Any, feature_id: str) -> bool:
    return harness_feature_config(invocation, feature_id).get("enabled") is True


def normalize_harness_timing(
    value: object,
    *,
    default: str = HARNESS_TIMING_BEFORE_TURN,
) -> str:
    clean_default = str(default or "").strip()
    if clean_default not in HARNESS_TIMINGS:
        clean_default = HARNESS_TIMING_BEFORE_TURN
    clean_value = str(value or "").strip()
    return clean_value if clean_value in HARNESS_TIMINGS else clean_default


def harness_timing_includes(
    config: dict[str, Any],
    phase: str,
    *,
    default: str = HARNESS_TIMING_BEFORE_TURN,
) -> bool:
    timing = normalize_harness_timing(config.get("timing"), default=default)
    clean_phase = str(phase or "").strip()
    if clean_phase == HARNESS_TIMING_BEFORE_TURN:
        return timing in {HARNESS_TIMING_BEFORE_TURN, HARNESS_TIMING_BOTH}
    if clean_phase == HARNESS_TIMING_AFTER_TOOL_BATCH:
        return timing in {
            HARNESS_TIMING_AFTER_TOOL_BATCH,
            HARNESS_TIMING_BOTH,
        }
    return False


def has_harness_tool(invocation: Any, tool_name: str) -> bool:
    clean_name = str(tool_name or "").strip()
    return bool(clean_name) and any(
        str(getattr(tool, "name", "") or "").strip() == clean_name
        for tool in tuple(getattr(invocation, "harness_tools", ()) or ())
    )


def attach_harness_tools(
    invocation: Any,
    tools: tuple[HarnessTool, ...],
) -> tuple[Any, int, str]:
    """Attach provider-neutral tools after capability and name checks.

    Only an Adapter that offers Portal-executed tools to the model takes them.
    """

    if PORTAL_TOOLS not in capabilities_of(invocation):
        return invocation, 0, f"requires_{PORTAL_TOOLS}"
    current = tuple(getattr(invocation, "harness_tools", ()) or ())
    requested = tuple(tools)
    for tool in requested:
        name = str(getattr(tool, "name", "") or "").strip()
        if not name:
            raise ValueError("Harness tool name required")
    updated = list(current)
    positions = {
        str(getattr(tool, "name", "") or "").strip(): index
        for index, tool in enumerate(updated)
        if str(getattr(tool, "name", "") or "").strip()
    }
    changed = 0
    for tool in requested:
        name = str(getattr(tool, "name", "") or "").strip()
        if name in positions:
            index = positions[name]
            existing = updated[index]
            if (
                not bool(getattr(existing, "expose_schema", True))
                and bool(getattr(tool, "expose_schema", True))
            ):
                updated[index] = tool
                changed += 1
            continue
        positions[name] = len(updated)
        updated.append(tool)
        changed += 1
    if not changed:
        return invocation, 0, "harness_tools_already_attached"
    return (
        replace(invocation, harness_tools=tuple(updated)),
        changed,
        "harness_tools_attached",
    )


def feature_supports_operation(feature: Any, operation: str) -> bool:
    raw_operations = getattr(
        feature,
        "supported_operations",
        frozenset({"turn"}),
    )
    return str(operation or "") in {
        str(item or "").strip()
        for item in raw_operations
        if str(item or "").strip()
    }


class HarnessFeature(Protocol):
    feature_id: str
    # Capabilities the feature needs from the Adapter, as alternatives (see
    # ``harness_capabilities.requires``).  A feature that declares nothing
    # runs on every Backend.
    requires: tuple[frozenset[str], ...]

    def apply(
        self,
        *,
        provider: Any,
        invocation: Any,
        context: Any,
        config: dict[str, Any],
        observer: Any = None,
    ) -> HarnessFeatureOutcome:
        ...


class AdaptiveHarnessPolicy(Protocol):
    def resolve(
        self,
        invocation: Any,
        configured_features: dict[str, Any],
    ) -> Any:
        ...

    def observe(
        self,
        *,
        decision: Any,
        details: dict[str, Any],
        result: object,
    ) -> bool:
        ...

    def begin_turn(self, decision: Any) -> Any:
        ...
