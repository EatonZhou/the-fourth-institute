"""Normalizing one authored Program wire: what its ends are, which ports each wire kind
connects, and how a Route delivers.
"""

from __future__ import annotations

import re
from typing import Any, Callable, NamedTuple

from management_common.limit_contract import normalize_optional_limit
from .. import blackboard_storage; from . import primitives as lineage_primitives
from .program_arguments import normalize_invoke_profiles
from .program_fields import _boolean, _client_key, _reject_unknown_fields
from .program_vocabulary import DEFAULT_EVENT_QUEUE_LIMIT, DEFAULT_EVENT_UNAVAILABLE_POLICY, EFFECT_FAILURE_EVENT_TYPE, EFFECT_OUTCOME_EVENT_TYPE, EVENT_UNAVAILABLE_POLICIES, MAX_EVENT_EXPIRES_AFTER_SECONDS, MAX_EVENT_QUEUE_LIMIT, MAX_TITLE_CHARS, PROGRAM_WIRE_KINDS, _CLIENT_KEY_RE, _HANDOFF_ID_RE, _RESIDENT_ID_RE, _WIRE_ID_RE, authoring_component_config
from .values import _integer, _text


_INVOKE_TARGET_KINDS = {"effect", "seed"}
_ROUTE_CONFIG_FIELDS = frozenset({
    "invoke_profiles",
    "valve",
    "all_arrived",
    "all_arrived_group",
    "packet_group",
    "max_traversals",
    "traversal_group",
    "limit_fallback_for",
    "limit_fallback_max",
    "migration_trace_ids",
    "include_envelope",
    "unavailable_policy",
    "queue_limit",
    "max_messages",
    "expires_after_seconds",
    "context_policy",
    "parallel",
})


class _WireEnds(NamedTuple):
    """What one wire connects: each end is a Resident, a component or neither."""

    source: str
    target: str
    source_resident: dict[str, Any] | None
    target_resident: dict[str, Any] | None
    source_component: dict[str, Any] | None
    target_component: dict[str, Any] | None

    @property
    def source_kind(self) -> str:
        return str((self.source_component or {}).get("kind") or "")

    @property
    def target_kind(self) -> str:
        return str((self.target_component or {}).get("kind") or "")


def _route_ports(ends: _WireEnds, source_port: str, target_port: str) -> tuple[str, str]:
    if ends.source_resident or ends.source_kind == "effect":
        source_port = source_port or "output"
        if source_port != "output" and not source_port.startswith("output:"):
            raise ValueError("Route 出口只能是 output 或 output:<Packet key>")
        if source_port.startswith("output:") and not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", source_port[7:]):
            raise ValueError("Route 的 Packet key 无效")
    elif ends.source_kind == "event_source":
        source_port = source_port or "output"
        if source_port != "output":
            if not source_port.startswith("output:") or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", source_port[7:]):
                raise ValueError("Event Source Route 出口只能是 output 或 output:<小写 key>")
            event_type = str(authoring_component_config(ends.source_component).get("event_type") or "")
            if event_type not in {EFFECT_OUTCOME_EVENT_TYPE, EFFECT_FAILURE_EVENT_TYPE}:
                raise ValueError("只有 Effect 结果事件支持命名 output 端口")
    else:
        raise ValueError("Route 的来源必须具有包输出端口")
    if not (ends.target_resident or ends.target_kind in _INVOKE_TARGET_KINDS):
        raise ValueError("Route 的目标必须具有输入端口")
    target_port = target_port or "invoke"
    if target_port != "invoke" and not re.fullmatch(r"invoke:[a-z][a-z0-9_-]{0,63}", target_port):
        raise ValueError(f"Route 的目标端口无效：{target_port}")
    target = ends.target_component or ends.target_resident or {}
    if target.get("control_kind") and target_port.startswith("invoke:"):
        count = target.get("control_settings", {}).get("input_count", 2 if target["control_kind"] in {"filter", "reducer"} else 1)
        if target_port not in {f"invoke:in_{n}" for n in range(1, count + 1)}:
            raise ValueError(f"目标节点没有输入引脚 {target_port}")
    return source_port, target_port


def _watch_ports(ends: _WireEnds, source_port: str, target_port: str) -> tuple[str, str]:
    if ends.source_kind != "event_source":
        raise ValueError("watch wire 的来源必须是 Event Source")
    if not (
        ends.target_resident
        or ends.target_component
        or _RESIDENT_ID_RE.fullmatch(ends.target)
        or _WIRE_ID_RE.fullmatch(ends.target)
        or _HANDOFF_ID_RE.fullmatch(ends.target)
    ):
        raise ValueError("watch wire 的目标必须是 Resident、组件、连线或工作区交接")
    source_port = source_port or "watch"
    if source_port != "watch" or target_port:
        raise ValueError("Watch 从 Event Source 的 watch 端点直接绑定观察对象，不使用目标端口")
    return source_port, target_port


def _target_ports(ends: _WireEnds, source_port: str, target_port: str) -> tuple[str, str]:
    if ends.source_kind != "effect":
        raise ValueError("target wire 的来源必须是 Effect")
    endpoints = list(authoring_component_config(ends.source_component).get("endpoints") or [])
    if not endpoints:
        raise ValueError("这个 Effect 没有声明具名端点")
    source_port = source_port or (endpoints[0] if len(endpoints) == 1 else "")
    if source_port not in endpoints:
        raise ValueError(f"Effect 没有名为 {source_port or '（空）'} 的端点")
    if not ends.target_resident and not ends.target_component and not _RESIDENT_ID_RE.fullmatch(ends.target):
        raise ValueError("target wire 只能指向当前 HATG 的 Resident 或组件")
    if target_port:
        raise ValueError("Target 从 Effect 的具名端点直接绑定对象，不使用目标端口")
    return source_port, target_port


def _attach_ports(ends: _WireEnds, source_port: str, target_port: str) -> tuple[str, str]:
    if not ends.source_resident:
        raise ValueError("attach wire 的来源必须是当前 Lineage 的 Resident")
    if ends.target_kind != "blackboard":
        raise ValueError("attach wire 的目标必须是黑板")
    source_port = source_port or "attach"
    if source_port != "attach" or target_port:
        raise ValueError("attach 把 Resident 直接绑定到黑板，不使用端口")
    return source_port, target_port


# Which ports each wire kind connects, and the default port of each end.
_WIRE_PORT_RULES: dict[str, Callable[[_WireEnds, str, str], tuple[str, str]]] = {
    "route": _route_ports,
    "watch": _watch_ports,
    "target": _target_ports,
    "attach": _attach_ports,
}


def _route_delivery_config(config: dict[str, Any], ends: _WireEnds) -> dict[str, Any]:
    """How a Route delivers: envelope, invocation profiles, queueing and limits."""

    _reject_unknown_fields(config, _ROUTE_CONFIG_FIELDS, "route wire config")
    result: dict[str, Any] = {}
    if config.get("include_envelope") is not None:
        result["include_envelope"] = _boolean(config["include_envelope"], False)
    if "valve" in config:
        valve = config.get("valve")
        if not isinstance(valve, dict):
            raise ValueError("Route 阀门必须是对象")
        if len(valve.get("conditions") or []) > 16:
            raise ValueError("Route 阀门最多包含 16 条规则")
        normalized_valve = lineage_primitives.normalize_packet_filter(valve)
        if normalized_valve.get("order_by") != "input" or normalized_valve.get("limit") is not None:
            raise ValueError("Route 阀门只支持 all/any 规则，不支持排序或数量截断")
        result["valve"] = {
            "mode": normalized_valve["mode"],
            "conditions": normalized_valve["conditions"],
        }
    if "all_arrived" in config:
        result["all_arrived"] = _boolean(config["all_arrived"], False)
    all_arrived_group = _text(config.get("all_arrived_group"), 120)
    if all_arrived_group:
        if not result.get("all_arrived"):
            raise ValueError("全部到齐分组必须启用 all_arrived")
        result["all_arrived_group"] = all_arrived_group
    if result.get("all_arrived") and not (ends.target_resident or ends.target_kind == "effect"):
        raise ValueError("全部到齐只适用于 Resident 或 Effect 输入端口")
    packet_group = config.get("packet_group")
    if packet_group is not None:
        if not result.get("all_arrived") or not isinstance(packet_group, dict):
            raise ValueError("packet_group 必须用于全部到齐输入且值为对象")
        strategy = _text(packet_group.get("strategy"), 40).lower() or "join"
        if strategy not in {"join", "first", "highest_priority"}:
            raise ValueError("packet_group.strategy 无效")
        output_key = _text(packet_group.get("output_key"), 64).lower() or "reduced"
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", output_key):
            raise ValueError("packet_group.output_key 无效")
        result["packet_group"] = {
            "strategy": strategy,
            "separator": _text(packet_group.get("separator"), 200) or "\n\n",
            "output_key": output_key,
        }
    if config.get("max_traversals") is not None:
        maximum_traversals = _integer(config.get("max_traversals"), 0)
        if maximum_traversals < 1 or maximum_traversals > 1000:
            raise ValueError("Route 次数上限必须为 1 至 1000")
        result["max_traversals"] = maximum_traversals
    traversal_group = _text(config.get("traversal_group"), 120)
    if traversal_group:
        result["traversal_group"] = traversal_group
    fallback_for = _text(config.get("limit_fallback_for"), 120)
    if fallback_for:
        result["limit_fallback_for"] = fallback_for
        fallback_max = _integer(config.get("limit_fallback_max"), 0)
        if fallback_max < 1 or fallback_max > 1000:
            raise ValueError("上限去向次数必须为 1 至 1000")
        result["limit_fallback_max"] = fallback_max
    trace_ids = config.get("migration_trace_ids")
    if trace_ids is not None:
        if not isinstance(trace_ids, list) or len(trace_ids) > 64:
            raise ValueError("迁移来源 ID 必须是最多 64 项的数组")
        normalized_trace = [_text(value, 120) for value in trace_ids]
        if any(not value for value in normalized_trace):
            raise ValueError("迁移来源 ID 不能为空")
        result["migration_trace_ids"] = list(dict.fromkeys(normalized_trace))
    profiles = normalize_invoke_profiles(config.get("invoke_profiles"))
    if profiles:
        result["invoke_profiles"] = profiles
    unavailable_policy = (
        _text(config.get("unavailable_policy"), 24).lower() or DEFAULT_EVENT_UNAVAILABLE_POLICY
    )
    if unavailable_policy not in EVENT_UNAVAILABLE_POLICIES:
        raise ValueError("Invoke wire 的不可消费策略必须是 drop、latest 或 queue")
    result["unavailable_policy"] = unavailable_policy
    result["expires_after_seconds"] = max(
        0, min(MAX_EVENT_EXPIRES_AFTER_SECONDS, _integer(config.get("expires_after_seconds"), 0)),
    )
    if unavailable_policy == "queue":
        result["queue_limit"] = max(
            1, min(MAX_EVENT_QUEUE_LIMIT, _integer(config.get("queue_limit"), DEFAULT_EVENT_QUEUE_LIMIT)),
        )
    maximum = normalize_optional_limit(config.get("max_messages"))
    if maximum is not None:
        if not ends.target_resident:
            raise ValueError("发送消息次数上限只适用于指向 Resident 的 Route")
        result["max_messages"] = maximum
    # How the target Resident runs a delivery (decision_481dc4e6292c):
    # "session" keeps time and file work in the Resident's session.
    # "fresh" also isolates manual tasks, including DeliverMessage Effects.
    context_policy = _text(config.get("context_policy"), 16).lower()
    if context_policy:
        if context_policy not in {"session", "fresh"}:
            raise ValueError('Invoke wire 的 context_policy 只能是 "session" 或 "fresh"')
        result["context_policy"] = context_policy
    # An Effect that needs no ordering (a Family Router) takes each
    # Event as it comes, several at once; Residents keep their order.
    if _boolean(config.get("parallel"), False):
        if ends.target_kind != "effect":
            raise ValueError("只有指向 Effect 的 Invoke wire 可以并行投递")
        result["parallel"] = True
    return result


def _normalize_wire(
    raw: object,
    *,
    residents: dict[str, dict[str, Any]],
    components: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    item = raw if isinstance(raw, dict) else {}
    # Other extra request fields are dropped; the removed owner field is refused.
    if "function_block_instance_id" in item:
        raise ValueError("wire 不接受字段：function_block_instance_id")
    wire_id = _text(item.get("id"), 110).lower()
    if not _WIRE_ID_RE.fullmatch(wire_id):
        raise ValueError("Lineage 原语 wire id 无效")
    kind = _text(item.get("kind"), 32).lower()
    if kind not in PROGRAM_WIRE_KINDS:
        raise ValueError("Lineage 原语 wire kind 无效")
    source = _text(item.get("source"), 110).lower()
    target = _text(item.get("target"), 110).lower()
    if not source or not target or source == target:
        raise ValueError("Lineage 原语 wire 必须连接两个不同端点")
    ends = _WireEnds(
        source, target,
        residents.get(source), residents.get(target),
        components.get(source), components.get(target),
    )
    source_port, target_port = _WIRE_PORT_RULES[kind](
        ends, _text(item.get("source_port"), 80), _text(item.get("target_port"), 80),
    )
    result: dict[str, Any] = {
        "id": wire_id,
        "kind": kind,
        "source": source,
        "target": target,
        **_client_key(item),
    }
    label = _text(item.get("label"), MAX_TITLE_CHARS)
    if label:
        result["label"] = label
    result["source_port"] = source_port
    if target_port:
        result["target_port"] = target_port
    if kind == "watch":
        return result
    config = item.get("config") if isinstance(item.get("config"), dict) else {}
    if kind == "attach":
        _reject_unknown_fields(config, ("access",), "attach wire config")
        access = _text(config.get("access"), 16).lower()
        if access not in blackboard_storage.ATTACH_ACCESS:
            raise ValueError("attach wire 的 access 必须是 read、write 或 read_write")
        result["config"] = {"access": access}
        return result
    if kind == "target":
        # A Target binds its object directly and has no delivery settings.
        _reject_unknown_fields(config, (), "target wire config")
        return result
    result["config"] = _route_delivery_config(config, ends)
    return result
