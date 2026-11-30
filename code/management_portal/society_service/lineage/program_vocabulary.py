"""What a Lineage Program is made of: component and wire kinds, configuration fields,
limits and identifier patterns, and the accessors of a component's authored config.

A new kind, field or limit is declared here; the modules that normalize, compile and
check Programs read it from here.
"""

from __future__ import annotations

import re
from typing import Any

from . import primitive_definitions as lineage_primitive_definitions, primitives as lineage_primitives
from .values import _text


PROGRAM_COMPONENT_KINDS = {
    "event_source",
    "effect",
    "seed",
    "blackboard",
}
# ``attach`` joins a Resident to a blackboard (decision_ed2c1ed5c245); it is a passive binding like Watch.
PROGRAM_WIRE_KINDS = {"route", "target", "watch", "attach"}
EVENT_SOURCE_TYPES = set(
    lineage_primitive_definitions.type_definitions("event")
)
DEFAULT_EVENT_SOURCE_TYPE = lineage_primitive_definitions.default_type(
    "event"
)
EVENT_SOURCE_AUTHORING_CONFIG_FIELDS = (
    lineage_primitive_definitions.config_field_names("event")
)
# An Effect runs a script of instruction calls (decision_4adcc1ff2f2c "Effect：用脚本组合指令").
EFFECT_CONFIG_FIELDS = {"script", "endpoints", "failure_recipients", "script_draft", "script_review_required"}
EFFECT_ENDPOINT_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
MAX_EFFECT_ENDPOINTS = 8
SEED_CONFIG_FIELDS = {
    "seed_type", "summary", "artifact_path", "source_resident_id", "status",
    "promoted_resident_id", "promotion_purpose", "created_by", "created_at", "promoted_at",
    "dismissed_at", "dismissed_by", "dismissal_reason",
    "dismissal_source", "updated_at",
}
EFFECT_OUTCOME_EVENT_TYPE = "effect.succeeded"
EFFECT_FAILURE_EVENT_TYPE = "effect.failed"
EVENT_SOURCE_OBSERVER_TYPES = set(
    lineage_primitive_definitions.event_types_watching("event_source")
    | lineage_primitive_definitions.event_types_watching("wire")
)
EVENT_SOURCE_DELIVERY_OBSERVER_TYPES = set(
    lineage_primitive_definitions.event_types_watching("wire")
)
EVENT_SOURCE_EFFECT_OBSERVER_TYPES = set(
    lineage_primitive_definitions.event_types_watching("effect")
)
EVENT_SOURCE_HANDOFF_OBSERVER_TYPES = set(
    lineage_primitive_definitions.event_types_watching("handoff")
)
BLACKBOARD_EVENT_TYPES = set(
    lineage_primitive_definitions.event_types_watching("blackboard")
)


MAX_TITLE_CHARS = 120
MAX_PATH_CHARS = 800
EVENT_UNAVAILABLE_POLICIES = {"drop", "latest", "queue"}
DEFAULT_EVENT_UNAVAILABLE_POLICY = "queue"
DEFAULT_EVENT_QUEUE_LIMIT = 10
MAX_EVENT_QUEUE_LIMIT = 100
MAX_EVENT_EXPIRES_AFTER_SECONDS = 7 * 24 * 60 * 60
MAX_EVENT_FIRES = 100_000
STATE_CONDITION_OPERATORS = {
    "exists",
    "missing",
    "equals",
    "not_equals",
    "greater_than",
    "greater_or_equal",
    "less_than",
    "less_or_equal",
}

_COMPONENT_ID_RE = re.compile(
    r"^(?:event_source|effect|seed|blackboard)_"
    r"[a-z0-9][a-z0-9_-]{2,95}$"
)
_WIRE_ID_RE = re.compile(r"^wire_[a-z0-9][a-z0-9_-]{2,95}$")
_CLIENT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
_FUNCTION_BLOCK_ID_RE = re.compile(r"^fbi_[0-9a-f]{12}$")
_LINEAGE_ID_RE = re.compile(r"^lineage_[0-9a-f]{12}$")
_RESIDENT_ID_RE = lineage_primitives.RESIDENT_ID_RE


def authoring_component_config(
    component: dict[str, Any],
) -> dict[str, Any]:
    """Return the only persisted/API configuration boundary for a component."""

    config = component.get("config")
    if not isinstance(config, dict):
        component_id = str(component.get("id") or "（未知组件）")
        raise ValueError(f"Program component {component_id} 缺少 config")
    return config


def authoring_event_type(component: dict[str, Any]) -> str:
    """Read an Event type from the canonical authoring configuration."""

    event_type = _text(
        authoring_component_config(component).get("event_type"),
        80,
    ).lower()
    if event_type not in EVENT_SOURCE_TYPES:
        raise ValueError(f"未知的 Event Source 类型：{event_type or '（空）'}")
    return event_type


_HANDOFF_ID_RE = re.compile(r"^handoff_[a-z0-9][a-z0-9_-]{2,95}$")
