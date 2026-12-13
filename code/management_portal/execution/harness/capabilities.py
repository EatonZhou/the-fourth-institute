"""What the Agent Harness may rely on in a Backend Adapter.

Each name states one ability of an Adapter.  ``AgentProvider`` declares which
of them a Backend has; a Harness feature declares which it needs.  The Harness
compares the two and never looks at the Backend's name.
"""
from __future__ import annotations

from collections.abc import Iterable

from .capability_names import (
    NATIVE_MCP as NATIVE_MCP,
    CONTEXT_USAGE_EVENTS as CONTEXT_USAGE_EVENTS,
    NATIVE_IMAGE_INPUT as NATIVE_IMAGE_INPUT,
    SUBAGENTS as SUBAGENTS,
    SUBAGENT_EVENTS as SUBAGENT_EVENTS,
    SUBAGENT_STOP as SUBAGENT_STOP,
    HARNESS_CAPABILITIES as HARNESS_CAPABILITIES,
    PORTAL_TOOLS as PORTAL_TOOLS,
    NATIVE_TOOL_EVENTS as NATIVE_TOOL_EVENTS,
    ACTIVE_TURN_INPUT as ACTIVE_TURN_INPUT,
    AUTO_COMPACT_THRESHOLD as AUTO_COMPACT_THRESHOLD,
    ERROR_CONTINUATION as ERROR_CONTINUATION,
    INPUT_IMAGE_DETAIL as INPUT_IMAGE_DETAIL,
    TURN_REASONING_EFFORT as TURN_REASONING_EFFORT,
)
from .requirements import (
    Requirement as Requirement,
    requires as requires,
    provider_capabilities as provider_capabilities,
    invocation_capabilities as invocation_capabilities,
    adapter_capabilities as adapter_capabilities,
    unmet_requirement as unmet_requirement,
    feature_requirement as feature_requirement,
)
from .features import HARNESS_FEATURES


def default_feature_requirements() -> dict[str, Requirement]:
    """Requirements of the features ``default_agent_harness`` registers."""

    return {name: feature_requirement(definition.feature_class())
            for name, definition in HARNESS_FEATURES.items()}


def available_feature_ids(capabilities: Iterable[str]) -> list[str]:
    """The registered features a Backend with these capabilities can run."""

    available = frozenset(capabilities)
    return [
        feature_id
        for feature_id, requirement in default_feature_requirements().items()
        if not unmet_requirement(requirement, available)
    ]
