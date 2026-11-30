"""Pure graph rewrites from removed packet components to port/wire settings."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import logging
from typing import Any


LEGACY_KINDS = frozenset({"loop", "filter", "selector", "reducer"})
LOGGER = logging.getLogger(__name__)


class PortMigrationError(ValueError):
    pass


def _identity(item: dict[str, Any]) -> str:
    return str(item.get("id") or item.get("key") or "")


def _new_identity(seed: str, *, template: bool, used: set[str]) -> str:
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]
    candidate = f"migrated_{digest}" if template else f"wire_{digest}"
    if candidate in used:
        raise PortMigrationError(f"生成迁移连线 ID 冲突：{candidate}")
    used.add(candidate)
    return candidate


def _combined_config(*configs: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for config in configs:
        for key, value in config.items():
            if key == "valve":
                if isinstance(value, dict):
                    _valve(result, value)
                continue
            if key == "migration_trace_ids":
                _trace(result, *(str(item) for item in value or []))
                continue
            if key == "all_arrived":
                result["all_arrived"] = bool(result.get("all_arrived") or value)
                continue
            if key in {"max_traversals", "traversal_group", "limit_fallback_for", "limit_fallback_max", "all_arrived_group", "packet_group"}:
                if key in result and result[key] != value:
                    raise PortMigrationError(f"相邻连线的 {key} 设置冲突，不能安全合并")
                result[key] = deepcopy(value)
                continue
            # The later config belongs to the final target hop. Settings that
            # governed delivery into a removed pass-through component no
            # longer apply once that boundary is erased.
            result[key] = deepcopy(value)
    return result


def _trace(config: dict[str, Any], *ids: str) -> None:
    prior = config.get("migration_trace_ids")
    values = list(prior) if isinstance(prior, list) else []
    config["migration_trace_ids"] = list(dict.fromkeys([*values, *(value for value in ids if value)]))


def _deduplicate_routes(wires: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[Any, ...], dict[str, Any]] = {}
    result: list[dict[str, Any]] = []
    for wire in wires:
        if wire.get("kind") != "route":
            result.append(wire)
            continue
        key = (wire.get("source"), wire.get("source_port"), wire.get("target"), wire.get("target_port"))
        previous = grouped.get(key)
        if previous is None:
            grouped[key] = wire
            result.append(wire)
            continue
        left, right = previous.get("config") or {}, wire.get("config") or {}
        left_base = {k: v for k, v in left.items() if k not in {"valve", "migration_trace_ids"}}
        right_base = {k: v for k, v in right.items() if k not in {"valve", "migration_trace_ids"}}
        if left_base != right_base:
            raise PortMigrationError("迁移后出现相同端点但设置不同的连线，不能安全合并")
        left_valve, right_valve = left.get("valve"), right.get("valve")
        if left_valve and right_valve:
            left_conditions = list(left_valve.get("conditions") or [])
            right_conditions = list(right_valve.get("conditions") or [])
            if (left_valve.get("mode") == "all" and len(left_conditions) == 1
                    and right_valve.get("mode") == "all" and len(right_conditions) == 1):
                left["valve"] = {"mode": "any", "conditions": [*left_conditions, *right_conditions]}
            elif left_valve != right_valve:
                raise PortMigrationError("相同目标的条件组无法安全合并为一条阀门")
        elif right_valve:
            left["valve"] = deepcopy(right_valve)
        _trace(left, *_identity_list(wire), *_identity_list(previous))
        _trace(left, *(left.get("migration_trace_ids") or []), *(right.get("migration_trace_ids") or []))
    return result


def _identity_list(wire: dict[str, Any]) -> list[str]:
    return [_identity(wire)] if _identity(wire) else []


def _valve(config: dict[str, Any], selection: dict[str, Any]) -> None:
    incoming = deepcopy(selection)
    prior = config.get("valve")
    if not isinstance(prior, dict):
        config["valve"] = incoming
        return
    left = list(prior.get("conditions") or [])
    right = list(incoming.get("conditions") or [])
    left_mode, right_mode = prior.get("mode", "all"), incoming.get("mode", "all")
    if left_mode == right_mode == "all":
        config["valve"] = {"mode": "all", "conditions": [*left, *right]}
    elif left_mode == right_mode == "any" and len(left) == len(right) == 1:
        config["valve"] = {"mode": "all", "conditions": [left[0], right[0]]}
    else:
        raise PortMigrationError("相邻阀门条件无法用单个 all/any 条件组无损合并")


def _cross_routes(
    component: dict[str, Any],
    incoming: list[dict[str, Any]],
    outgoing: list[dict[str, Any]],
    *,
    template: bool,
    used_ids: set[str],
    selector_matches: dict[str, dict[str, Any]] | None = None,
    reducer: bool = False,
) -> list[dict[str, Any]]:
    if not incoming or not outgoing:
        raise PortMigrationError(f"{_identity(component)} 缺少输入或输出连线")
    result = []
    for in_index, source in enumerate(incoming):
        for out_index, target in enumerate(outgoing):
            wire = deepcopy(target)
            source_id = _identity(source)
            target_id = _identity(target)
            if in_index == 0 and out_index == 0:
                # Preserve one existing edge identity in place.
                wire["id" if "id" in wire else "key"] = source_id
            else:
                identity_key = "key" if template else "id"
                wire[identity_key] = _new_identity(
                    f"{_identity(component)}:{source_id}:{target_id}",
                    template=template,
                    used=used_ids,
                )
            wire["source"] = source.get("source")
            wire["source_port"] = source.get("source_port") or "output"
            wire["target"] = target.get("target")
            wire["target_port"] = target.get("target_port") or "invoke"
            config = _combined_config(source.get("config") or {}, target.get("config") or {})
            if selector_matches is not None:
                branch = str(target.get("source_port") or "").removeprefix("branch:")
                match = selector_matches.get(branch)
                if match is None:
                    raise PortMigrationError(f"Selector 分支 {branch} 缺少匹配规则")
                _valve(config, match)
            if reducer:
                config["all_arrived"] = True
                config["all_arrived_group"] = _identity(component)
                reducer_config = component.get("config") or {}
                config["packet_group"] = {
                    "strategy": str(reducer_config.get("reduce_strategy") or "join"),
                    "separator": str(reducer_config.get("reduce_separator") or "\n\n")[:200],
                    "output_key": str(reducer_config.get("output_key") or "reduced"),
                }
            _trace(config, _identity(component), source_id, target_id)
            wire["config"] = config
            result.append(wire)
    return result


def _rewrite_loop(
    component: dict[str, Any], incoming: list[dict[str, Any]], outgoing: list[dict[str, Any]],
    *, template: bool, used_ids: set[str],
) -> list[dict[str, Any]]:
    loop_id = _identity(component)
    config = component.get("config") or {}
    raw_maximum = config.get("max_rounds") or 1
    try:
        maximum: Any = int(raw_maximum)
    except (TypeError, ValueError):
        # Structure templates retain parameter expressions until placement.
        if not template or not (isinstance(raw_maximum, str) and raw_maximum.startswith("{{param.") and raw_maximum.endswith("}}")):
            raise PortMigrationError(f"{loop_id} 的次数上限不是可迁移的整数")
        maximum = raw_maximum
    continue_routes = [wire for wire in outgoing if wire.get("source_port") == "continue"]
    stop_routes = [wire for wire in outgoing if wire.get("source_port") == "stop"]
    if not continue_routes and not stop_routes:
        raise PortMigrationError(f"{loop_id} 没有可迁移的循环出口")
    result: list[dict[str, Any]] = []
    for source in incoming:
        target_port = str(source.get("target_port") or "invoke")
        choices = stop_routes if target_port == "done" else continue_routes
        for out_index, target in enumerate(choices):
            identity = _identity(source) if out_index == 0 else _new_identity(
                f"{loop_id}:{_identity(source)}:{_identity(target)}", template=template, used=used_ids,
            )
            wire = deepcopy(target)
            wire["id" if "id" in wire else "key"] = identity
            wire["source"] = source.get("source")
            wire["source_port"] = source.get("source_port") or "output"
            if target_port == "done":
                config_out = _combined_config(source.get("config") or {}, target.get("config") or {})
            else:
                config_out = _combined_config(source.get("config") or {}, target.get("config") or {})
                if target.get("source_port") == "continue":
                    config_out["max_traversals"] = maximum
                    config_out["traversal_group"] = loop_id
            _trace(config_out, loop_id, _identity(source), _identity(target))
            wire["config"] = config_out
            result.append(wire)
        if target_port != "done":
            for stop_index, target in enumerate(stop_routes):
                wire = deepcopy(target)
                wire["id" if "id" in wire else "key"] = _new_identity(
                    f"{loop_id}:{_identity(source)}:{_identity(target)}:limit",
                    template=template,
                    used=used_ids,
                )
                wire["source"] = source.get("source")
                wire["source_port"] = source.get("source_port") or "output"
                config_out = _combined_config(source.get("config") or {}, target.get("config") or {})
                config_out["limit_fallback_for"] = loop_id
                config_out["limit_fallback_max"] = maximum
                _trace(config_out, loop_id, _identity(source), _identity(target))
                wire["config"] = config_out
                result.append(wire)
    return result


def rewrite_graph(components: list[dict[str, Any]], wires: list[dict[str, Any]], *, template: bool = False):
    """Remove legacy components; preserve stable edge IDs and record provenance."""
    components = deepcopy(components)
    wires = deepcopy(wires)
    used_ids = {_identity(item) for item in wires}
    report: list[dict[str, str]] = []
    endpoint_aliases: dict[str, str] = {}
    while True:
        pending = [component for component in components if component.get("kind") in LEGACY_KINDS]
        if not pending:
            break
        pending_ids = {_identity(component) for component in pending}
        component = next((candidate for candidate in pending if not any(
            wire.get("kind") == "route" and wire.get("target") == _identity(candidate)
            and wire.get("source") in pending_ids for wire in wires
        )), None)
        if component is None:
            raise PortMigrationError("旧原语之间存在环，无法安全压平到端口与连线")
        kind = str(component.get("kind") or "")
        component_id = _identity(component)
        config = component.get("config") or {}
        if kind != "loop" and str(config.get("operator_implementation") or "rules") != "rules":
            raise PortMigrationError(f"{component_id} 使用 Resident 决策，不能无损迁移为端口设置")
        incoming = [wire for wire in wires if wire.get("kind") == "route" and wire.get("target") == component_id]
        outgoing = [wire for wire in wires if wire.get("kind") == "route" and wire.get("source") == component_id]
        if len(outgoing) == 1:
            endpoint_aliases[component_id] = str(outgoing[0].get("target") or "")
        elif kind == "loop":
            continue_targets = {str(wire.get("target") or "") for wire in outgoing if wire.get("source_port") == "continue"}
            if len(continue_targets) == 1:
                endpoint_aliases[component_id] = next(iter(continue_targets))
        if kind == "loop":
            replacements = _rewrite_loop(component, incoming, outgoing, template=template, used_ids=used_ids)
        elif kind == "filter":
            selection = deepcopy(config.get("selection") or {"mode": "all", "conditions": []})
            if selection.get("order_by") not in {None, "input"}:
                raise PortMigrationError(f"{component_id} 的排序无法用阀门表示")
            if selection.get("limit") is not None and not all(
                any(node.get("id") == wire.get("source") and node.get("kind") == "event_source" for node in components)
                for wire in incoming
            ):
                raise PortMigrationError(f"{component_id} 的数量截断无法用阀门表示")
            selection.pop("order_by", None)
            selection.pop("limit", None)
            replacements = _cross_routes(component, incoming, outgoing, template=template, used_ids=used_ids)
            for wire in replacements:
                _valve(wire["config"], selection)
        elif kind == "selector":
            branches = {str(branch.get("id") or ""): deepcopy(branch.get("match") or {}) for branch in config.get("branches") or []}
            replacements = _cross_routes(component, incoming, outgoing, template=template, used_ids=used_ids, selector_matches=branches)
        else:
            replacements = _cross_routes(component, incoming, outgoing, template=template, used_ids=used_ids, reducer=True)
        wires = [wire for wire in wires if wire not in incoming and wire not in outgoing]
        wires.extend(replacements)
        wires = _deduplicate_routes(wires)
        components.remove(component)
        report.append({"id": component_id, "kind": kind, "result": "rewritten"})
    def resolve_alias(object_id: str) -> str:
        visited = set()
        current = object_id
        while current in endpoint_aliases:
            if current in visited:
                raise PortMigrationError("旧原语目标引用形成循环")
            visited.add(current)
            current = endpoint_aliases[current]
        if current in {_identity(item) for item in components if item.get("kind") in LEGACY_KINDS}:
            raise PortMigrationError(f"旧原语 {object_id} 没有唯一可保留的目标端点")
        return current
    for wire in wires:
        if wire.get("kind") == "target" and wire.get("target") in endpoint_aliases:
            wire["target"] = resolve_alias(str(wire["target"]))
    return components, wires, report


def rewrite_lineage(lineage: dict[str, Any]):
    result = deepcopy(lineage)
    program = result.get("program") if isinstance(result.get("program"), dict) else {}
    components, wires, report = rewrite_graph(
        program.get("components") or [], program.get("wires") or [], template=False,
    )
    if report:
        program["components"] = components
        program["wires"] = wires
        result["program"] = program
    return result, report


def rewrite_template(template: dict[str, Any]):
    result = deepcopy(template)
    body = result.get("body") if isinstance(result.get("body"), dict) else {}
    if body.get("match"):
        raise PortMigrationError(f"{result.get('template_id') or result.get('builtin_key')} 含已禁止的模板来源或 match 规则")
    body.pop("match", None)
    if any(role.get("from") in {"fork", "match"} for role in body.get("roles") or []):
        raise PortMigrationError(f"{result.get('template_id') or result.get('builtin_key')} 含已禁止的模板来源")
    for role in body.get("roles") or []:
        if role.get("from") == "lineage_leader":
            role["from"] = "target"
    components, wires, report = rewrite_graph(
        body.get("components") or [], body.get("wires") or [], template=True,
    )
    if report:
        body["components"] = components
        body["wires"] = wires
        result["body"] = body
    return result, report


def migrate_lineage_rows(connection: Any) -> dict[str, Any]:
    """Rewrite persisted Lineage definitions under each owner's row lock.

    The operation has no schema dependency and is idempotent: only definitions
    containing a retired component kind are written, and each written graph
    advances exactly one revision. Existing operator checkpoints are retained
    verbatim and surfaced for explicit recovery review.
    """
    from . import data_definitions, data_runtime
    from .. import program_work_storage
    from .data_columns import now_iso_millis

    rows = connection.execute(
        "SELECT DISTINCT n.lineage_id FROM lineage_nodes n "
        "JOIN lineages l ON l.lineage_id=n.lineage_id "
        "WHERE n.deleted_at IS NULL AND l.deleted_at IS NULL "
        "AND n.node_type=ANY(%s) ORDER BY n.lineage_id",
        (sorted(LEGACY_KINDS),),
    ).fetchall()
    report: dict[str, Any] = {
        "schema": "tfi.port-component-migration.v1",
        "lineages": [],
        "orphan_operator_work": [],
    }
    retired_component_ids: set[str] = set()
    for row in rows:
        lineage_id = str(row["lineage_id"])
        data_runtime.lock_live_lineage(connection, lineage_id)
        definition = data_definitions.definition_from_connection(connection, lineage_id)
        before_revision = int(definition.get("revision") or 0)
        original_components = [
            deepcopy(item) for item in (definition.get("program") or {}).get("components") or []
            if isinstance(item, dict) and item.get("kind") in LEGACY_KINDS
        ]
        migrated, rewrites = rewrite_lineage(definition)
        if not rewrites:
            continue
        now = now_iso_millis()
        migrated["revision"] = before_revision + 1
        migrated["updated_at"] = now
        migrated["graph_updated_at"] = now
        projects = data_definitions.write_definition(connection, lineage_id, migrated)

        # In-flight legacy work belongs to the old component IDs. No checkpoint
        # is discarded or reinterpreted here; operations that cannot be resumed
        # after the graph rewrite remain in their durable rows for the report.
        work = program_work_storage.read(connection, lineage_id).get("component_states") or {}
        old_by_id = {str(item.get("id") or ""): str(item.get("kind") or "") for item in original_components}
        retired_component_ids.update(old_by_id)
        active_ids = {
            str(item.get("id") or "")
            for item in [*(definition.get("nodes") or []),
                         *((definition.get("program") or {}).get("components") or [])]
            if isinstance(item, dict) and str(item.get("id") or "")
        }
        preserved = []
        for operator_id, checkpoint in sorted(work.items()):
            if not isinstance(checkpoint, dict):
                checkpoint = {}
            pending = checkpoint.get("pending_deliveries") or {}
            inbox = checkpoint.get("inbox") or {}
            pending_ids = sorted(str(key) for key in pending) if isinstance(pending, dict) else []
            inbox_ids = sorted(str(key) for key in inbox) if isinstance(inbox, dict) else []
            kind = old_by_id.get(str(operator_id))
            # Effects and Residents may also have controls in this shared
            # collection. Keep their live rows in place without misreporting
            # them as abandoned operator checkpoints.
            if not kind and str(operator_id) in active_ids:
                continue
            if not kind:
                # Orphans are reported by the global query below, including
                # rows whose Lineage has no legacy component to rewrite.
                continue
            in_flight = bool(pending_ids or inbox_ids)
            record = {
                "operator_id": str(operator_id),
                "component_kind": kind or "",
                "state": (
                    "manual_recovery_required" if kind and in_flight else
                    "legacy_checkpoint_preserved" if kind else "orphan_preserved"
                ),
                "in_flight": in_flight,
                "checkpoint_fields": sorted(checkpoint),
                "pending_delivery_ids": pending_ids,
                "inbox_event_ids": inbox_ids,
                "reason": (
                    "旧组件 checkpoint 不携带可证明的触发来源和新 Route ID，保留原值等待人工恢复；"
                    "不会伪造为已接续。" if kind and in_flight else
                    "没有待投递或待收件工作；checkpoint 原样保留作为迁移记录。" if kind else
                    "checkpoint 没有对应的活动组件，按请求原样保留并列为孤立运行记录。"
                ),
            }
            preserved.append(record)
        report["lineages"].append({
            "lineage_id": lineage_id,
            "revision_before": before_revision,
            "revision_after": before_revision + 1,
            "components": rewrites,
            "preserved_operator_work": preserved,
            "project_ids": sorted(projects),
        })
    orphan_rows = connection.execute(
        "SELECT w.lineage_id,w.operator_id,w.checkpoint_json "
        "FROM operator_work w JOIN lineages l ON l.lineage_id=w.lineage_id "
        "AND l.deleted_at IS NULL LEFT JOIN lineage_nodes n ON n.lineage_id=w.lineage_id "
        "AND n.node_id=w.operator_id AND n.deleted_at IS NULL "
        "WHERE n.node_id IS NULL ORDER BY w.lineage_id,w.operator_id"
    ).fetchall()
    for row in orphan_rows:
        if str(row["operator_id"]) in retired_component_ids:
            # These checkpoints are already represented in the migrated
            # Lineage's preserved_operator_work report, not as independent
            # orphans created by removing their retired graph node.
            continue
        checkpoint = row["checkpoint_json"] if isinstance(row["checkpoint_json"], dict) else {}
        pending = checkpoint.get("pending_deliveries") or {}
        inbox = checkpoint.get("inbox") or {}
        report["orphan_operator_work"].append({
            "lineage_id": str(row["lineage_id"]),
            "operator_id": str(row["operator_id"]),
            "state": "orphan_preserved",
            "in_flight": bool(pending or inbox),
            "checkpoint_fields": sorted(checkpoint),
            "pending_delivery_ids": sorted(str(key) for key in pending) if isinstance(pending, dict) else [],
            "inbox_event_ids": sorted(str(key) for key in inbox) if isinstance(inbox, dict) else [],
            "reason": "checkpoint 没有对应的活动图节点；原样保留并列入迁移报告。",
        })
    report["counts"] = {
        "migrated_lineages": len(report["lineages"]),
        "rewritten_components": sum(len(item["components"]) for item in report["lineages"]),
        "legacy_checkpoints_preserved": sum(
            len(item["preserved_operator_work"]) for item in report["lineages"]
        ),
        "in_flight_manual_recovery": sum(
            sum(bool(work.get("in_flight")) for work in item["preserved_operator_work"])
            for item in report["lineages"]
        ),
        "orphan_checkpoints_preserved": len(report["orphan_operator_work"]),
    }
    return report
