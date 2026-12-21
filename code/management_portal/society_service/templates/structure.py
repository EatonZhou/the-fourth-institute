"""Build ordinary elements, then optionally group the newly created elements."""

from __future__ import annotations

import math
import secrets
from contextlib import contextmanager
from copy import deepcopy

from .registry import ApplyContext, TemplateError, result
from .values import NAME, render, render_script, replace_references
from ..lineage import aggregate as lineage_aggregate


def lineage_resident_nodes():
    from ..lineage import resident_nodes as lineage_resident_nodes

    return lineage_resident_nodes


def lineage_graph_edits():
    from ..lineage import graph_edits as lineage_graph_edits

    return lineage_graph_edits


def _info(lineage):
    return {
        item["id"]: {"id": item["id"], "title": item.get("title") or item["id"]}
        for item in lineage.get("nodes", [])
    }


def _render(value, ctx, roles):
    return render(
        value,
        ctx.parameters,
        roles=roles,
        lineage_id=ctx.lineage_id,
        title=ctx.title,
    )


def _placeholder_roles(ctx, anchors=None):
    roles = {
        item["key"]: {"id": f"resident_{index:012x}", "title": item["key"]}
        for index, item in enumerate(ctx.template["body"]["roles"], start=1)
    }
    return {**roles, **(anchors or {})}


@contextmanager
def _created_roles(ctx):
    created = []
    try:
        yield created
    except Exception:
        if created:
            lineage_graph_edits().commit_lineage_edit(
                ctx.lineage_id,
                ctx.actor,
                lambda body: None,
                reason="清理未能施加的模板 Resident",
                resident_ids=created,
            )
        raise


def _parts(ctx, roles):
    """Build one fresh set of components and wires from the template draft."""
    body = ctx.template["body"]
    elements = {}
    components = []
    wires = []
    keys = {}
    made = {}

    def build(definition, skip):
        item = _render(
            {key: value for key, value in definition.items() if key not in skip},
            ctx,
            roles,
        )
        if item.get("kind") == "effect" and "script" in definition.get("config", {}):
            item["config"]["script"] = render_script(
                definition["config"]["script"],
                ctx.parameters,
                roles=roles,
                lineage_id=ctx.lineage_id,
                title=ctx.title,
            )
        return item

    for definition in body["components"]:
        identity = definition["kind"] + "_" + secrets.token_hex(6)
        item = build(definition, {"key"})
        item["id"] = identity
        made[definition["key"]] = identity
        keys[identity] = definition["key"]
        components.append(item)
    for definition in body["wires"]:
        def endpoint(key):
            if key in roles:
                return roles[key]["id"]
            return made[key]

        identity = "wire_" + secrets.token_hex(6)
        item = build(definition, {"key", "source", "target"})
        item.update(
            id=identity,
            source=endpoint(definition["source"]),
            target=endpoint(definition["target"]),
        )
        keys[identity] = definition["key"]
        wires.append(item)
    return components, wires, keys


def _preflight(ctx):
    from ..lineage.program import normalize_program

    roles = _placeholder_roles(ctx)
    components, wires, _ = _parts(ctx, roles)
    try:
        normalize_program(
            {"components": components, "wires": wires},
            lineage_nodes=list(roles.values()),
        )
    except ValueError as exc:
        raise TemplateError(str(exc)) from exc


def _role_reporting(value):
    """Reporting is independent of provider-specific runtime settings."""
    from ..resident import reporting as resident_reporting
    if not isinstance(value, dict) or not isinstance(value.get("settings", {}), dict):
        raise TemplateError("角色及其 settings 必须是对象")
    settings = value.get("settings", {})
    policies = []
    for owner in (settings, value):
        if "reporting" in owner:
            try:
                policies.append(resident_reporting.normalize(owner["reporting"]))
            except ValueError as error:
                raise TemplateError(str(error)) from error
    if len(policies) == 2 and policies[0] != policies[1]:
        raise TemplateError("同一角色选择的 reporting 与 settings.reporting 冲突")
    return policies[-1] if policies else None


def _preflight_providers(ctx):
    definitions = ctx.template["body"]["roles"]
    for role in definitions:
        _role_reporting(role)
        _role_reporting(ctx.resident_settings.get(role["key"], {}))


def create_role(ctx, role, roles, near=""):
    from ..resident import protocol as resident_protocol

    chosen = ctx.resident_settings.get(role["key"], {})
    provider = chosen.get("provider") or role.get("provider") or ""
    settings = {
        **(role.get("settings", {}) if not provider or provider == (role.get("provider") or "codex") else {}),
        **chosen.get("settings", {}),
    }
    account = chosen.get("account") or role.get("account", "")
    title = str(_render(role.get("title") or ctx.title, ctx, roles))
    role_policy = _role_reporting(_render(role, ctx, roles))
    chosen_policy = _role_reporting(_render(chosen, ctx, roles))
    policy = chosen_policy if chosen_policy is not None else role_policy
    runtime_settings = dict(_render(settings, ctx, roles))
    runtime_settings.pop("reporting", None)
    if role["from"] == "new":
        payload = {
            "title": title,
            "backend": provider,
            "runtime_settings": runtime_settings,
            **({"reporting": policy} if policy is not None else {}),
        }
        if near:
            payload["near_resident_id"] = near
        else:
            payload.update(
                {
                    axis: ctx.target[axis]
                    for axis in ("x", "y")
                    if ctx.target.get(axis) is not None
                }
            )
        if account:
            payload["backend_route_id"] = account
        created = lineage_resident_nodes().create_lineage_resident(ctx.lineage_id, payload, ctx.actor)
        resident_id = created["resident"]["resident_id"]
    else:
        raise TemplateError("结构模板角色只能使用 target 或 new 来源")
    return {"id": resident_id, "title": title}


class StructureKind:
    key = "structure"
    title = "放入结构"
    targets = ("resident", "selection", "canvas")

    def normalize(self, template):
        from ..lineage.program_vocabulary import PROGRAM_COMPONENT_KINDS, PROGRAM_WIRE_KINDS

        body = template["body"]
        if "match" in body:
            raise TemplateError("结构模板不再接受已有元素或改写规则")
        keys = set()
        role_keys = set()
        for collection in ("roles", "components", "wires"):
            body.setdefault(collection, [])
            if not isinstance(body[collection], list):
                raise TemplateError(f"{collection} 必须是列表")
            for item in body[collection]:
                if (
                    not isinstance(item, dict)
                    or not isinstance(item.get("key"), str)
                    or not NAME.fullmatch(item["key"])
                    or item["key"] in keys
                ):
                    raise TemplateError("结构元素需要唯一的局部 key")
                keys.add(item["key"])
                from ..lineage.control_nodes import control_fields
                control_fields(item, "resident" if collection == "roles" else item.get("kind"))
                if collection == "roles":
                    if item.get("from") not in {"target", "new"}:
                        raise TemplateError("未知角色来源")
                    for removed in ("fork_of", "fork_mode", "recent_rounds"):
                        if removed in item:
                            raise TemplateError(f"角色来源 {removed} 已移除")
                    if not isinstance(item.get("settings", {}), dict):
                        raise TemplateError("角色 settings 必须是对象")
                    _role_reporting(item)
                    role_keys.add(item["key"])
                elif item.get("kind") not in (
                    PROGRAM_COMPONENT_KINDS
                    if collection == "components"
                    else PROGRAM_WIRE_KINDS
                ):
                    raise TemplateError(f"未知 {collection} kind")
                if not isinstance(item.get("config", {}), dict):
                    raise TemplateError("config 必须是对象")
                if "config_from" in item:
                    raise TemplateError("结构模板不能沿用已有元素配置")
        relative = set()
        if "organization" in body:
            from .family_duty_sources import validate
            relative = validate(body)
        endpoints = role_keys | {item["key"] for item in body["components"]} | relative
        for wire in body["wires"]:
            if (
                wire.get("source") not in endpoints
                or wire.get("target") not in endpoints
            ):
                raise TemplateError(f"连线 {wire['key']} 引用了不存在或将删除的角色、组件")
        # Template-local coordinates translate around the explicit binding anchor.
        if "layout" in body:
            if not isinstance(body["layout"], dict):
                raise TemplateError("layout 必须是对象")
            for point in body["layout"].values():
                if not isinstance(point, dict) or not all(
                    isinstance(point.get(axis), (int, float))
                    and not isinstance(point.get(axis), bool)
                    and math.isfinite(point[axis])
                    for axis in ("x", "y")
                ):
                    raise TemplateError("layout 坐标必须是数字")
            body["layout"] = {
                key: {"x": round(point["x"], 2), "y": round(point["y"], 2)}
                for key, point in body["layout"].items()
                if key in endpoints
            }
        body.setdefault("function_block", True)
        if not isinstance(body["function_block"], bool):
            raise TemplateError("function_block 必须是布尔值")
        if "duty" in body:
            from ..graph.block_authoring import DUTY_CATEGORIES, normalize_memory
            duty = body["duty"]
            if not isinstance(duty, dict) or set(duty) - {"description", "category", "memory"}:
                raise TemplateError("职责模板仅保存说明、类别和记忆，不保存持有者身份")
            if duty.get("category", "custom") not in DUTY_CATEGORIES:
                raise TemplateError("未知职责类别")
            if "description" in duty and not isinstance(duty["description"], str):
                raise TemplateError("职责说明必须为文本")
            if "memory" in duty:
                duty["memory"] = normalize_memory(duty["memory"])
            if not body["function_block"] or not any(role["from"] == "target" for role in body["roles"]):
                raise TemplateError("职责模板需要目标 Resident 空位和 Function Block")
            if (duty.get("memory") or {}).get("level") == "trigger":
                targets = {role["key"] for role in body["roles"] if role["from"] == "target"}
                if not any(wire["target"] in targets and wire["kind"] != "watch" for wire in body["wires"]):
                    raise TemplateError("触发层职责提示词需要触发目标 Resident 的连线")
        samples = {
            spec["name"]: spec.get(
                "default",
                spec.get("options", [None])[0]
                if spec["type"] == "enum"
                else {
                    "integer": 1,
                    "number": 1,
                    "duration": 60,
                    "boolean": False,
                    "text": "",
                }.get(spec["type"], ""),
            )
            for spec in template["parameters"]
        }
        if relative or "organization" in body:
            return template
        _preflight(
            ApplyContext(
                "lineage_000000000001", template, samples, {}, "", template["title"]
            )
        )
        return template

    def describe(self, template):
        body = template["body"]
        steps = []
        for role in body["roles"]:
            if role["from"] == "new":
                steps.append(f"新建 Resident：{role.get('title') or role['key']}。")
        for component in body["components"]:
            config = component.get("config", {})
            event = config.get("event_type")
            if event == "time.reached":
                title = component.get("title", component["key"])
                if config.get("recurrence_kind") == "calendar":
                    frequency = config.get("calendar_frequency", "daily")
                    when = {
                        "daily": "每天",
                        "weekly": f"每周 {config.get('calendar_weekdays', 'mon')}",
                        "monthly": f"每月 {config.get('calendar_day', 1)} 日",
                    }.get(frequency, "按日历")
                    timezone_name = config.get("timezone", "UTC")
                    clock = "系统本地时间" if timezone_name == "local" else f"时区 {timezone_name}"
                    steps.append(
                        f"{when} {config.get('calendar_time', '09:00')}"
                        f"（{clock}）触发“{title}”。"
                    )
                else:
                    steps.append(
                        f"按周期 {config.get('interval_seconds', '')} 秒触发“{title}”。"
                    )
            elif event == "manual.triggered":
                steps.append(
                    f"提供手动事件“{component.get('title', component['key'])}”。"
                )
            elif event:
                steps.append(f"收到 {event} 时触发后续连线。")
        labels={r['key']:r.get('title') or ('目标 Resident' if r['from']=='target' else '新 Resident') for r in body['roles']}
        labels.update({c['key']:c.get('title') or c['kind'] for c in body['components']})
        for wire in body["wires"]:
            source,target=labels.get(wire['source'],wire['source']),labels.get(wire['target'],wire['target'])
            steps.append(f'“{source}”监听“{target}”。' if wire['kind']=='watch' else
                         f'“{source}”引用“{target}”。' if wire['kind']=='target' else
                         f'“{source}”触发后，把输出交给“{target}”。')
        # A template that only changes existing elements leaves no block behind.
        creates = bool(
            body["components"]
            or body["wires"]
            or any(role["from"] == "new" for role in body["roles"])
        )
        if body["function_block"] and creates:
            steps.append("将新建元素封装为 Function Block，目标 Resident 保留在块外。")
        return {
            "steps": steps or ["放入指定结构。"],
            "persistent": creates,
            "roles": [
                deepcopy(role)
                for role in body["roles"]
                if role["from"] == "new"
            ],
        }

    def editor(self):
        return {
            "fields": [
                {"name": "roles", "type": "array", "label": "角色"},
                {"name": "components", "type": "array", "label": "组件"},
                {"name": "wires", "type": "array", "label": "连线"},
                {
                    "name": "function_block",
                    "type": "boolean",
                    "label": "封装为 Function Block",
                    "default": True,
                },
            ]
        }

    def _targets(self, ctx):
        body = ctx.template["body"]
        lineage = lineage_aggregate.read_lineage(ctx.lineage_id, actor=ctx.actor)
        info = _info(lineage)
        needs_target = any(role["from"] == "target" for role in body["roles"])
        targets = ctx.target["resident_ids"] if needs_target else [None]
        if needs_target and not targets:
            raise TemplateError("结构需要目标 Resident")
        known = {role["key"] for role in body["roles"] if role["from"] == "new"}
        if set(ctx.resident_settings) - known:
            raise TemplateError("resident_settings 引用了非新建角色")
        return lineage, info, targets

    def preview(self, ctx):
        if "organization" in ctx.template["body"]:
            return standalone(ctx,dry_run=True)
        """What applying would find, delete, update and create, without changing anything."""
        body = ctx.template["body"]
        _lineage, _info, targets = self._targets(ctx)
        _preflight(ctx)
        entries = []
        for target in targets:
            entry = {"target_resident_id": target or "", "created": {}, "error": ""}
            entries.append(entry)
            entry["created"] = {
                "roles": sum(role["from"] == "new" for role in body["roles"]),
                "components": len(body["components"]),
                "wires": len(body["wires"]),
            }
        return result("预览施加结果。", preview=entries)

    def apply(self, ctx):
        if "organization" in ctx.template["body"]:
            return standalone(ctx,dry_run=False)
        from ..graph import block_domain as function_block_domain
        from ..graph.template_instances import capture
        from . import structure_layout

        body = ctx.template["body"]
        lineage, info, targets = self._targets(ctx)
        _preflight(ctx)
        _preflight_providers(ctx)
        outcome = result()
        for target in targets:
            roles = {
                role["key"]: info[target]
                for role in body["roles"]
                if role["from"] == "target"
            } if target else {}
            keys = {}
            with _created_roles(ctx) as created:
                for role in body["roles"]:
                    key = role["key"]
                    if role["from"] != "target":
                        roles[key] = create_role(ctx, role, roles, target or "")
                        created.append(roles[key]["id"])
                        keys[roles[key]["id"]] = key
                components, wires, element_keys = _parts(ctx, roles)
                keys.update(element_keys)
                destination = next(node for node in lineage['nodes'] if node['id'] == target) if target else ctx.target
                layout = structure_layout.placed(body, {axis: destination.get(axis, 50) for axis in ('x', 'y')})
                positioned = {identity: layout[key] for identity, key in keys.items() if key in layout}
                placement_request = {'authored_positions': {row['id']: positioned[row['id']] for row in components if row['id'] in positioned}}
                if created:
                    from ..lineage import lifecycle as lineage_lifecycle
                    lineage_lifecycle.update_lineage_layout(ctx.lineage_id, {'positions': [
                        {'object_id': identity, **positioned[identity]} for identity in created if identity in positioned
                    ]}, ctx.actor)

                def edit(current, components=components, wires=wires):
                    from ..lineage.control_nodes import control_fields
                    markers = {roles[role["key"]]["id"]: control_fields(role, "resident")
                               for role in body["roles"] if role.get("control_kind")}
                    for node in current["nodes"]:
                        if node["id"] in markers:
                            fields = markers[node["id"]]
                            settings = fields["control_settings"]
                            if settings.get("group"):
                                settings["group"] = _render(settings["group"], ctx, roles)
                            node.update(fields)
                    current.setdefault("program", {}).setdefault(
                        "components", []
                    ).extend(deepcopy(components))
                    current["program"].setdefault("wires", []).extend(deepcopy(wires))

                ids = [
                    *created,
                    *(item["id"] for item in components),
                    *(item["id"] for item in wires),
                ]
                bindings = [(key, node["id"], "resident") for key,node in roles.items()]
                bindings.extend((keys[item["id"]], item["id"], kind)
                                for items,kind in ((components,"component"),(wires,"wire")) for item in items)
                if body["function_block"] and (ids or body.get("duty", {}).get("memory")):
                    block = function_block_domain.functionalize(
                        ctx.lineage_id,
                        ids,
                        ctx.actor,
                        title=ctx.title,
                        template_id=ctx.template["template_id"],
                        element_keys=keys,
                        edit=edit,
                        x=ctx.target.get("x"),
                        y=ctx.target.get("y"),
                        duty=_duty(ctx, target, roles),
                        record_application=capture(ctx.template, ctx.parameters, ctx.actor, elements=bindings),
                        placement_request=placement_request,
                    )
                    outcome["function_block_ids"].append(block["id"])
                else:
                    lineage_graph_edits().commit_lineage_edit(
                        ctx.lineage_id, ctx.actor, edit, reason="施加结构模板", placement_request=placement_request,
                        record_application=capture(ctx.template, ctx.parameters, ctx.actor, elements=bindings, ungrouped=True)
                    )
                outcome["created"]["resident_ids"].extend(created)
                outcome["created"]["component_ids"].extend(
                    item["id"] for item in components
                )
                outcome["created"]["wire_ids"].extend(item["id"] for item in wires)
        outcome["summary"] = (
            f"已施加 {ctx.template['title']}，生成 {len(outcome['function_block_ids'])} 个 Function Block。"
        )
        return outcome


def _duty(ctx, target, roles):
    """Applied to a Resident, the block becomes that Resident's duty (decision_13725a7900f6)."""
    if not target:
        return None
    template = ctx.template
    definition = _render(ctx.template["body"].get("duty", {}), ctx, roles)
    return {
        "holder_id": target,
        "description": template.get("description") or template["title"],
        "category": "common" if template.get("builtin_key") else "custom",
        "parameters": deepcopy(ctx.parameters),
        **definition,
    }


def _layout(lineage, keys):
    nodes = {item["id"]: item for item in lineage.get("nodes", [])}
    components = {item["id"]: item for item in lineage.get("program", {}).get("components", [])}
    return {
        keys[identity]: {"x": item["x"], "y": item["y"]}
        for identity, item in {**nodes, **components}.items()
        if identity in keys
        and all(
            isinstance(item.get(axis), (int, float))
            and not isinstance(item.get(axis), bool)
            for axis in ("x", "y")
        )
    }


def from_selection(lineage_id, element_ids, actor):
    from management_portal.hatg.catalog.resident import SETTINGS_FIELDS

    from ..resident import protocol as resident_protocol

    lineage = lineage_aggregate.read_lineage(lineage_id, actor=actor)
    if len(element_ids) == 1:
        duty_block = next((item for item in lineage.get("function_blocks", []) if item["id"] == element_ids[0] and item.get("duty")), None)
        if duty_block:
            from .duty_capture import capture
            return capture(lineage, duty_block)
    blocks = {item["id"]: item for item in lineage.get("function_blocks", [])}
    selected = set()

    def expand(identity):
        if identity in selected:
            return
        selected.add(identity)
        if identity in blocks:
            for element in blocks[identity]["elements"]:
                expand(element["id"])

    for identity in element_ids:
        expand(identity)
    nodes = {item["id"]: item for item in lineage.get("nodes", [])}
    components = {
        item["id"]: item for item in lineage.get("program", {}).get("components", [])
    }
    wires = {item["id"]: item for item in lineage.get("program", {}).get("wires", [])}
    if not selected or selected - set(nodes) - set(components) - set(wires) - set(
        blocks
    ):
        raise TemplateError("选区包含不存在的元素")
    # A selected pair brings along its connecting wires.
    selected.update(
        identity
        for identity, wire in wires.items()
        if wire["source"] in selected and wire["target"] in selected
    )
    roles = []
    copied_components = []
    copied_wires = []
    keys = {}
    for identity in sorted(selected & nodes.keys()):
        node = nodes[identity]
        if not identity.startswith("resident_"):
            continue
        key = f"resident_{len(roles) + 1}"
        record = resident_protocol.get_resident(identity, actor)
        configuration = resident_protocol.get_resident_runtime_settings(identity, actor)
        settings = {
            key: deepcopy(value)
            for key, value in configuration["runtime_settings"].items()
            if key in SETTINGS_FIELDS and key != "backend_route_id"
        }
        settings["reporting"] = deepcopy(configuration["reporting"])
        roles.append(
            {
                "key": key,
                "from": "new",
                "title": node.get("title") or key,
                "provider": record.get("provider") or "codex",
                "account": record.get("account") or "",
                "settings": settings,
            }
        )
        keys[identity] = key
    for identity in sorted(selected & components.keys()):
        item = components[identity]
        key = f"component_{len(copied_components) + 1}"
        keys[identity] = key
        copied_components.append(
            {
                "key": key,
                "kind": item["kind"],
                "title": item.get("title", ""),
                "config": deepcopy(item.get("config", {})),
            }
        )
    for identity in sorted(selected & wires.keys()):
        wire = wires[identity]
        for endpoint in (wire["source"], wire["target"]):
            if endpoint not in keys:
                if endpoint not in nodes or not endpoint.startswith("resident_"):
                    raise TemplateError("选区外的组件也需要加入选区")
                key = f"target_{len(roles) + 1}"
                roles.append(
                    {
                        "key": key,
                        "from": "target",
                        "description": nodes[endpoint].get("title", ""),
                    }
                )
                keys[endpoint] = key
        copied_wires.append(
            {
                "key": f"wire_{len(copied_wires) + 1}",
                "kind": wire["kind"],
                "source": keys[wire["source"]],
                "target": keys[wire["target"]],
                **{
                    field: deepcopy(wire[field])
                    for field in ("source_port", "target_port", "config", "observations")
                    if field in wire
                },
            }
        )
    resident_references = {
        identity: "{{role." + key + ".id}}"
        for identity, key in keys.items()
        if identity.startswith("resident_")
    }

    copied_components = replace_references(copied_components, resident_references)
    copied_wires = replace_references(copied_wires, resident_references)
    # The graph editor starts from the arrangement the selection had on the canvas.
    layout = {
        keys[identity]: {"x": item["x"], "y": item["y"]}
        for identity, item in {**nodes, **components}.items()
        if identity in keys
        and all(
            isinstance(item.get(axis), (int, float))
            and not isinstance(item.get(axis), bool)
            for axis in ("x", "y")
        )
    }
    title = (
        blocks[element_ids[0]]["title"]
        if len(element_ids) == 1 and element_ids[0] in blocks
        else "选区模板"
    )
    return {
        "kind": "structure",
        "category": "structure",
        "title": title,
        "description": "",
        "targets": ["resident", "selection"]
        if any(role["from"] == "target" for role in roles)
        else ["canvas", "resident", "selection"],
        "parameters": [],
        "body": {
            "roles": roles,
            "components": copied_components,
            "wires": copied_wires,
            "layout": layout,
            "function_block": True,
        },
    }


KIND = StructureKind()


def normalize_duties(entries, holder):
    """Validate each declaration with the standalone structure template contract."""
    from .normalization import normalize_template

    if not isinstance(entries, list):
        raise TemplateError('职责须为有序列表')
    seen = set()
    normalized = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {'key', 'title', 'parameters', 'body'}:
            raise TemplateError('职责需要 key、标题、参数与结构正文')
        template = normalize_template(deepcopy({**entry, 'kind': 'structure', 'targets': ['resident']}), KIND)
        owner = template['body'].get('organization', {})
        key = owner.get('task')
        if not key or key != entry['key'] or key in seen or owner.get('holder') != holder:
            raise TemplateError('职责 key 必须唯一并与持有者和工作场景一致')
        seen.add(key)
        normalized.append({field:template[field] for field in entry})
    return normalized


def standalone(ctx, *, dry_run):
    from ..family import role_composition as family_role_composition, roles as family_roles; from ..lineage import graph_edits as lineage_graph_edits
    from .family_reconcile import reconcile_in_body
    from .family_duty_sources import validate_dependencies, bind_local_members

    targets=ctx.target['resident_ids']
    if len(targets)!=1:
        raise TemplateError('请选择组织范围内唯一的职责持有者')
    source=ctx.template
    relative=source['body']['organization']
    holder,task=relative['holder'],relative['task']
    key='facade' if holder=='organization' else holder

    def edit(body):
        parent=next((row for row in body['function_blocks'] if row.get('family',{}).get(key)==targets[0]),None)
        if not parent or parent['family'].get('personal_ama_id'):
            raise TemplateError('职责需要绑定普通 Family 的对应持有者')
        if task=='review':
            from ..family.definition import find_review_duty
            if find_review_duty(body,parent):
                raise TemplateError('此 Family 已安装周期组织回顾；请编辑或先撤下现有职责')
        children = [d for role in family_roles.role_blocks(body,parent) for d in family_roles.duties(body,role)]
        children.extend(family_roles.organization_duties(body,parent))
        sources = {}
        for child in children:
            structure=child['duty']['parameters'].get('family_structure')
            if structure:
                metadata=structure['organization']
                sources[(metadata['holder'],metadata['task'])]=structure
        sources[(holder,task)]=source['body']
        validate_dependencies(sources,(holder,task))
        if holder=='organization':
            block=family_role_composition.install_organization_duty(body,parent,source,ctx.actor,ctx.parameters)
        else:
            role=next((row for row in family_roles.role_blocks(body,parent) if row['role']['key']==holder),None)
            if not role:
                raise TemplateError('请先安装对应角色')
            block=family_role_composition.install_source_duty(body,parent,role,source,ctx.actor,ctx.parameters)
        bind_local_members(body, parent, members)
        reconcile_in_body(body,parent,ctx.actor,installing=True)
        return block['id']

    from ..lineage.member_staging import MemberStaging
    from ..graph.template_instances import capture
    with MemberStaging(ctx.actor, preview=dry_run) as members:
        _,bid=lineage_graph_edits.commit_lineage_edit(ctx.lineage_id,ctx.actor,edit,
            reason='施加组织相对职责',dry_run=dry_run,members=members,
            record_application=capture(ctx.template, ctx.parameters, ctx.actor))
    return result('预览施加职责' if dry_run else '已施加职责',function_block_ids=[] if dry_run else [bid],
                  preview=[{'title':source['title'],'summary':task}] if dry_run else [])
