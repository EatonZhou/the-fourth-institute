"""Family recipe values and the roster reconciliation that generates a Family's structure."""
from __future__ import annotations

import copy
import secrets
from typing import Mapping

from management_common.actor_identity import canonical_actor_id
from ..family import familize as facts, review_duty as family_review_duty, role_composition as family_role_composition, tasks as family_tasks; from .. import personal_assistant
from ..family.definition import FAMILY_ROUTER_SCRIPT, FAMILY_ROUTE_RELAY_SCRIPT
from .registry import TemplateError


def router_steward_bindings(definition):
    """Repair the missing argument on existing stock Family routes, by ownership.

    Return only the absent binding. No IDs, scripts, tasks, or authored values
    are replaced, and removed roles/edges are never recreated.
    """
    from ..family.definition import family_elements
    components={c['id']:c for c in definition['program']['components']}
    wires={w['id']:w for w in definition['program']['wires']}
    additions={}
    for block in definition.get('function_blocks', []):
        if not block.get('family', {}).get('steward'):
            continue
        elements=family_elements(definition,block)
        routes=[e['id'] for e in elements if e.get('key')=='route']
        effects=[e['id'] for e in elements if e.get('key')=='router']
        if len(routes)!=1 or len(effects)!=1:
            continue
        wire=wires.get(routes[0]);effect=components.get(effects[0])
        if not wire or not effect or wire.get('target')!=effect['id'] or effect.get('config', {}).get('script')!=FAMILY_ROUTER_SCRIPT:
            continue
        profile=wire.get('config', {}).get('invoke_profiles', {}).get('effect')
        if isinstance(profile,dict) and 'steward' not in profile.get('arguments', {}):
            additions[wire['id']]={'steward':{'value':block['family']['steward']}}
    return additions

# New roles keep the execution account unassigned until one is selected.
# A saved recipe or explicit application setting can still pin each worker.
RESIDENT_ROLES = [
    {"key": "steward", "title": "steward", "from": "new"},
    {"key": "router", "title": "Router", "from": "new"},
]


def values(values: Mapping) -> dict:
    unknown = set(values) - {"goal", "route_threshold", "review_interval_seconds"}
    if unknown:
        raise TemplateError("未知 Family 参数：" + "、".join(sorted(unknown)))
    resolved = {"goal": "", "route_threshold": 60, "review_interval_seconds": 86400, **values}
    for name in ("route_threshold", "review_interval_seconds"):
        if isinstance(resolved[name], bool) or not isinstance(resolved[name], int):
            raise TemplateError(f"{name} 必须是整数")
    if not 0 <= resolved["route_threshold"] <= 100:
        raise TemplateError("route_threshold 必须在 0–100 之间")
    if resolved["review_interval_seconds"] <= 0:
        raise TemplateError("review_interval_seconds 必须大于零")
    if not isinstance(resolved["goal"], str):
        raise TemplateError("goal 必须是文字")
    return resolved


def validate_resident_settings(value: Mapping | None) -> dict:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TemplateError("resident_settings 必须是对象")
    if set(value) - {role["key"] for role in RESIDENT_ROLES}:
        raise TemplateError("Family 起始设置只接受 steward 和 router")
    for role, chosen in value.items():
        if not isinstance(chosen, Mapping) or set(chosen) - {"provider", "account", "settings"}:
            raise TemplateError(f"{role} 起始设置只接受 provider、account、settings")
        for field in ("provider", "account"):
            if field in chosen and not isinstance(chosen[field], str):
                raise TemplateError(f"{role}.{field} 必须是文字")
        if "provider" in chosen and not chosen["provider"].strip():
            raise TemplateError(f"{role}.provider 不能为空")
        if "settings" in chosen and not isinstance(chosen["settings"], Mapping):
            raise TemplateError(f"{role}.settings 必须是对象")
    return copy.deepcopy(dict(value))


def resident_settings(*layers: Mapping | None) -> dict:
    """Built-in defaults, saved template defaults, then this application's choices."""
    resolved = {role["key"]: {key: copy.deepcopy(role[key]) for key in ("provider", "account", "settings") if key in role}
                for role in RESIDENT_ROLES}
    for layer in layers:
        for role, chosen in validate_resident_settings(layer).items():
            previous = resolved[role]
            # Accounts and model settings belong to one Provider; never carry
            # them to another when only the Provider is overridden.
            if chosen.get("provider", previous.get("provider")) != previous.get("provider"):
                previous = {}
            resolved[role] = {**previous, **chosen,
                              "settings": {**previous.get("settings", {}), **chosen.get("settings", {})}}
    return resolved


def install_review(body, steward, actor, template):
    return family_review_duty.install(body, steward, actor, template, reconcile=reconcile_in_body)


def reconcile_in_body(body: dict, block: dict, actor: str, *, installing=False) -> None:
    family = block["family"]
    if not family.get("role_bindings"):
        old_timer = next((e["id"] for e in block["elements"] if e.get("key") == "periodic_review"), None)
        if old_timer:
            interval = next((c["config"].get("interval_seconds") for c in body["program"]["components"]
                             if c["id"] == old_timer), None)
            if interval:
                family["review_interval_seconds"] = interval
    previous_tasks = family_tasks.configured(body, block)
    family_review_duty.adopt(body, block)
    with family_role_composition.bound_duties(body, block, installing=installing):
        _reconcile_family_program(body, block, actor)
    current = family_tasks.configured(body, block)
    overrides = {key: value for key, value in previous_tasks.items() if key in current
                 and family_tasks.saved_fields(value) != family_tasks.saved_fields(current[key])}
    if overrides:
        route_id = next(e["id"] for e in family_tasks.task_elements(body, block) if e.get("key") == "route")
        route = next(w for w in body["program"]["wires"] if w["id"] == route_id)
        args = route["config"]["invoke_profiles"]["effect"]["arguments"]
        args.setdefault("family_tasks", {"value": {}})["value"].update(overrides)


def _reconcile_family_program(body: dict, block: dict, actor: str) -> None:
    """Reconcile generated components and wires by local key; preserve their IDs."""
    family = block["family"]
    personal = bool(family.get("personal_ama_id"))
    elements = block.setdefault("elements", [])
    previous = {e.get("key"): e for e in elements if facts.is_generated(e)}
    generated = []
    program = body.setdefault("program", {})
    components, wires = program.setdefault("components", []), program.setdefault("wires", [])
    component_by_id = {c["id"]: c for c in components}
    wire_by_id = {w["id"]: w for w in wires}

    def put(key, kind, **fields):
        element_kind = "wire" if kind in {"route", "watch", "target", "attach"} else "component"
        old = previous.get(key)
        object_id = old["id"] if old else ("wire" if element_kind == "wire" else kind) + "_" + secrets.token_hex(6)
        collection, index = (wires, wire_by_id) if element_kind == "wire" else (components, component_by_id)
        item = index.get(object_id)
        if item is None:
            item = {"id": object_id, "kind": kind}
            if element_kind == "component" and canonical_actor_id(actor).startswith("resident_"):
                item["created_by_principal_id"] = canonical_actor_id(actor)
            collection.append(item)
        fields = copy.deepcopy(fields)
        if kind == "event_source" and item.get("config"):
            # The event editor owns schedule/threshold choices. Roster sync owns watches.
            fields["config"] = {**fields.get("config", {}), **item["config"]}
        tasks = family_tasks.defaults(key, personal=personal) if kind == "route" else {}
        if tasks:
            old_profiles = item.get("config", {}).get("invoke_profiles", {})
            saved = next((p.get("arguments", {}).get("family_tasks", {}).get("value", {})
                          for p in old_profiles.values() if "family_tasks" in p.get("arguments", {})), {})
            for trigger, task in tasks.items():
                task.update(family_tasks.saved_fields(saved.get(trigger, {})))
            profile = next(iter(fields["config"]["invoke_profiles"].values()))
            profile.setdefault("arguments", {})["family_tasks"] = {"value": tasks}
        item.update(fields)
        generated.append({"id": object_id, "kind": element_kind, "key": key})
        return object_id

    if personal:
        declare_family_program(body, block, put)
    else:
        from . import family_duty_sources
        family_duty_sources.emit(body, block, put)
    # Roster reconciliation owns only generated structure. Ordinary workflows
    # retain their objects, contracts and occurrence identities.
    owned = {e["id"] for e in elements if facts.is_generated(e)}
    deleted = owned - {e["id"] for e in generated}
    program["components"] = [c for c in components if c["id"] not in deleted]
    program["wires"] = [w for w in wires if w["id"] not in deleted and w["source"] not in deleted and w["target"] not in deleted]
    block["elements"] = [e for e in elements if not facts.is_generated(e)] + generated


def declare_family_program(body, block, put):
    """Declare builtin recipe data. Ordinary runtime assembly consumes the templates."""
    family = block['family']
    personal = bool(family.get('personal_ama_id'))
    facade, steward, router = (family[k] for k in ('facade', 'steward', 'router'))

    inbox = put("facade_inbox", "event_source", title="门面收到消息", config={"event_type": "resident.message_received"})
    put("watch_facade", "watch", source=inbox, target=facade, config={})
    effect = put("router", "effect", title="Family Router", config={"script": FAMILY_ROUTER_SCRIPT, "endpoints": []})
    relay = put("route_relay", "effect", title="转交所选成员", config={"script": FAMILY_ROUTE_RELAY_SCRIPT, "endpoints": []})
    arguments = {"router": router, "steward": steward}
    put("route", "route", source=inbox, target=effect, config={"parallel": True, "invoke_profiles": {"effect": {
        "arguments": {key: {"value": value} for key, value in arguments.items()}}}})
    # Each Router choice is a request of its own: one still waiting to be relayed
    # must not make the wire drop the next one.
    put("relay", "route", source=router, target=relay, config={"parallel": True, "invoke_profiles": {"effect": {"arguments": {
        "steward": {"value": steward},
        "threshold": {"value": family["route_threshold"]}}}}})
