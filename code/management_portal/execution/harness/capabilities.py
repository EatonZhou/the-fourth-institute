"""What the Agent Harness may rely on in a Backend Adapter.

Each name states one ability of an Adapter.  ``AgentProvider`` declares which
of them a Backend has; a Harness feature declares which it needs.  The Harness
compares the two and never looks at the Backend's name.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .capability_names import (
    PORTAL_TOOLS as PORTAL_TOOLS,
    NATIVE_MCP as NATIVE_MCP,
    NATIVE_TOOL_EVENTS as NATIVE_TOOL_EVENTS,
    ACTIVE_TURN_INPUT as ACTIVE_TURN_INPUT,
    AUTO_COMPACT_THRESHOLD as AUTO_COMPACT_THRESHOLD,
    CONTEXT_USAGE_EVENTS as CONTEXT_USAGE_EVENTS,
    ERROR_CONTINUATION as ERROR_CONTINUATION,
    NATIVE_IMAGE_INPUT as NATIVE_IMAGE_INPUT,
    INPUT_IMAGE_DETAIL as INPUT_IMAGE_DETAIL,
    TURN_REASONING_EFFORT as TURN_REASONING_EFFORT,
    SUBAGENTS as SUBAGENTS,
    SUBAGENT_EVENTS as SUBAGENT_EVENTS,
    SUBAGENT_STOP as SUBAGENT_STOP,
    HARNESS_CAPABILITIES as HARNESS_CAPABILITIES,
)

# A feature's ``requires`` is a tuple of alternatives; each alternative is a
# set of capabilities that together let one part of the feature work.  The
# feature can be planned when at least one alternative is satisfied.
Requirement = tuple[frozenset[str], ...]


def requires(*alternatives: Iterable[str]) -> Requirement:
    return tuple(frozenset(alternative) for alternative in alternatives)


def provider_capabilities(provider_id: object, route: object = "") -> frozenset[str]:
    """The capabilities the Backend ``provider_id`` declares (none if unknown)."""

    from ..providers.edition import active_declaration

    definition = active_declaration(str(provider_id or "").strip())
    if definition is None:
        return frozenset()
    return definition.harness_capabilities(str(route or "").strip())


def _invocation_route(invocation: Any) -> str:
    session = getattr(invocation, "session", None)
    request = getattr(invocation, "request", None)
    options = getattr(request, "runtime_options", None)
    options = options if isinstance(options, dict) else {}
    return str(
        getattr(session, "backend_route_id", "")
        or options.get("provider_profile")
        or ""
    ).strip()


def invocation_capabilities(invocation: Any) -> frozenset[str]:
    """The capabilities of the Backend this invocation is addressed to."""

    request = getattr(invocation, "request", None)
    return provider_capabilities(
        getattr(request, "provider", ""),
        _invocation_route(invocation),
    )


def adapter_capabilities(provider: Any, invocation: Any = None) -> frozenset[str]:
    """The capabilities of the Adapter that will run the turn.

    An Adapter object may declare ``harness_capabilities`` itself; otherwise
    the declaration of its Backend in the Provider catalog applies.
    """

    declared = getattr(provider, "harness_capabilities", None)
    if declared is not None and not callable(declared):
        return frozenset(str(item) for item in declared)
    return provider_capabilities(
        getattr(provider, "provider_id", ""),
        _invocation_route(invocation) if invocation is not None else "",
    )


def unmet_requirement(requirement: Requirement, capabilities: Iterable[str]) -> str:
    """``""`` when a feature can be planned, else ``requires_<capability>``.

    The reason names the first capability missing from the feature's first
    alternative, which is the feature's main way of working.
    """

    if not requirement:
        return ""
    available = frozenset(capabilities)
    if any(alternative <= available for alternative in requirement):
        return ""
    missing = sorted(requirement[0] - available)
    return f"requires_{missing[0]}" if missing else ""


def feature_requirement(feature: Any) -> Requirement:
    """A feature's declared requirement; a feature that declares none runs anywhere."""

    raw = getattr(feature, "requires", ())
    if not isinstance(raw, (tuple, list)):
        return ()
    return tuple(
        frozenset(str(item) for item in alternative)
        for alternative in raw
        if isinstance(alternative, (frozenset, set, tuple, list))
    )


def default_feature_requirements() -> dict[str, Requirement]:
    """Requirements of the features ``default_agent_harness`` registers."""

    from .core import HARNESS_FEATURES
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
