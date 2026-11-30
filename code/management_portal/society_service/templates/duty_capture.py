"""Capture a duty's program and memory, replacing external identities with slots."""
from copy import deepcopy
import json

from .registry import TemplateError


def capture(lineage, block):
    from ..family.review_duty import capture as capture_review
    from ..lineage.state import _normalize_lineage_payload
    from .family_reconcile import install_review
    from .registry import template_id

    current = _capture_installed_review(lineage, block, normalize=_normalize_lineage_payload)
    if current is not None:
        return current

    review = capture_review(lineage, block, template_id=template_id("family_review"),
                            install_recipe=install_review, normalize=_normalize_lineage_payload)
    if review is not None:
        from .family_duty_sources import definitions
        source=next(row for row in definitions() if row['builtin_key']=='family_review')
        body=source['body']
        body['duty']['description']=review['description']
        body['duty']['memory']['prompt']=review['body']['guide']
        body['organization']['prompt']=review['body']['prompt']
        source['parameters'][0]['default']=review['body']['interval_seconds']
        return {**review,'kind':'structure','body':body,'parameters':source['parameters']}
    nodes = {item["id"]: item for item in lineage.get("nodes", [])}
    components = {item["id"]: item for item in lineage["program"]["components"]}
    wires = {item["id"]: item for item in lineage["program"]["wires"]}
    items = {**nodes, **components, **wires}
    owned = {element["id"] for element in block["elements"]}
    if owned - components.keys() - wires.keys():
        raise TemplateError("含 Resident 或嵌套职责的模板请在角色／组织模板中整理")
    holder = block["duty"]["holder_id"]
    keys = {identity: f"item_{index}" for index, identity in enumerate(sorted(owned))}
    roles, matches = [], []
    if holder in nodes:
        keys[holder] = "target"
        roles.append({"key": "target", "from": "target"})

    def endpoint(identity):
        if identity in keys:
            return keys[identity]
        item = items.get(identity)
        if item is None:
            raise TemplateError("无法将这个外部对象转换为模板引用")
        key = keys[identity] = f"external_{len(matches)}"
        row = {"key": key, "kind": "resident" if identity in nodes else item["kind"],
               "op": "keep", "where": {"title": item["title"]} if item.get("title") else {}}
        matches.append(row)
        if identity in wires:
            row.update(source=endpoint(item["source"]), target=endpoint(item["target"]))
        return key

    copied_wires = []
    for identity in sorted(owned & wires.keys()):
        wire = wires[identity]
        copied_wires.append({"key": keys[identity], "kind": wire["kind"],
                             "source": endpoint(wire["source"]), "target": endpoint(wire["target"]),
                             **{field: deepcopy(wire[field]) for field in ("source_port", "target_port", "config", "label") if field in wire}})
    copied_components = [{"key": keys[identity], "kind": components[identity]["kind"],
                          "title": components[identity].get("title", ""), "config": deepcopy(components[identity].get("config", {}))}
                         for identity in sorted(owned & components.keys())]

    def references(value):
        if isinstance(value, dict):
            return {key: references(item) for key, item in value.items()}
        if isinstance(value, list):
            return [references(item) for item in value]
        if isinstance(value, str):
            for identity, key in keys.items():
                # Template-owned component IDs are resolved by endpoints; tokens
                # only name roles and matches, whose identities exist at binding.
                if identity not in owned:
                    namespace = "role" if identity == holder and roles else "match"
                    value = value.replace(identity, "{{" + namespace + "." + key + ".id}}")
        return value

    body = {"roles": roles, "components": references(copied_components), "wires": references(copied_wires),
            "match": matches, "function_block": True,
            "layout": {keys[identity]: {axis: items[identity][axis] for axis in ("x", "y")}
                       for identity in owned & components.keys() if all(isinstance(items[identity].get(axis), (int, float)) for axis in ("x", "y"))}}
    if roles:
        body["duty"] = references({key: deepcopy(value) for key, value in block["duty"].items() if key in {"description", "category", "memory"}})
    return {"kind": "structure", "category": "structure", "title": block["title"],
            "description": block["duty"]["description"], "parameters": [],
            "targets": ["resident"] if roles else ["canvas"], "body": body}


def _capture_installed_review(lineage, block, *, normalize):
    """Keep the installed portable source; prove its emitted graph is lossless."""
    from ..family import roles
    from ..family.definition import family_elements
    from . import family_duty_sources
    from .persistence import get_persisted

    duty = block.get("duty", {})
    parameters = duty.get("parameters", {})
    structure = parameters.get("family_structure")
    if not structure or structure.get("organization", {}).get("task") != "review":
        return None
    parent = next((parent for parent in lineage["function_blocks"] if parent.get("family")
                   and any(role["role"]["key"] == "steward"
                           and role["role"]["duties"].get("review") == block["id"]
                           and any(child["id"] == block["id"] for child in roles.duties(lineage, role))
                           for role in roles.role_blocks(lineage, parent))), None)
    if (not parent or duty["holder_id"] != parent["family"]["steward"]
            or structure["organization"]["holder"] != "steward"):
        raise TemplateError("回顾职责必须属于当前 Family 的 Steward 角色")
    try:
        source = get_persisted(parameters["source"]["template_id"])
    except KeyError as exc:
        raise TemplateError("职责来源不可用，无法无损捕获原参数声明") from exc
    if source["version"] != parameters["source"]["version"]:
        raise TemplateError("职责来源版本已变化，无法无损捕获原参数声明")
    specs = deepcopy(source["parameters"])
    arguments = deepcopy(parameters.get("family_arguments", {}))
    if not parameters.get("standalone_arguments"):
        # A role-installed duty renders Family overrides. Capture their effective
        # values for a future standalone installation, then prove that rendering.
        context = family_duty_sources.context(lineage, parent)
        for spec in specs:
            if spec["name"] in context:
                arguments[spec["name"]] = deepcopy(context[spec["name"]])
    for spec in specs:
        if spec["name"] in arguments:
            spec["default"] = deepcopy(arguments[spec["name"]])
    if set(arguments) - {spec["name"] for spec in specs}:
        raise TemplateError("职责含无法捕获的参数")
    draft = deepcopy(structure)
    # Memory/description are editable duty source, not runtime identity metadata.
    for key in ("description", "category", "memory"):
        if key in duty:
            draft["duty"][key] = deepcopy(duty[key])
    draft["organization"]["prompt"] = parameters["prompt"]
    probe = deepcopy(lineage)
    child = next(row for row in probe["function_blocks"] if row["id"] == block["id"])
    child["duty"]["parameters"].update(
        family_structure=draft, family_arguments=arguments, standalone_arguments=True)
    probe_parent = next(row for row in probe["function_blocks"] if row["id"] == parent["id"])
    bound = {e["key"]: e["id"] for e in family_elements(lineage, parent) if e.get("key")}
    expected_keys = {row["key"] for row in draft["components"] + draft["wires"]}
    owned = {e.get("key"): e["id"] for e in block["elements"]}
    if len(owned) != len(block["elements"]) or len(set(owned.values())) != len(owned):
        raise TemplateError("回顾职责含重复归属，不能无损捕获")
    emitted = {}
    def put(key, kind, **fields):
        identity = bound.get(key, "missing:" + key)
        if key in expected_keys:
            emitted[key] = {"id": identity, "kind": kind, **({"x": 0.0, "y": 0.0} if kind not in family_duty_sources.WIRE_KINDS else {}), **deepcopy(fields)}
        return identity
    family_duty_sources.emit(probe, probe_parent, put)
    if set(owned) != set(emitted) or any(owned[key] != row["id"] for key, row in emitted.items()):
        raise TemplateError("回顾职责含无法无损记录的图增删，请保留实例编辑")
    ids = set(owned.values())
    actual_ids = [row["id"] for section in ("components", "wires")
                  for row in lineage["program"][section] if row["id"] in ids]
    if set(actual_ids) != ids or len(actual_ids) != len(ids):
        raise TemplateError("回顾职责图不完整，不能无损捕获")
    for section in ("components", "wires"):
        for i, row in enumerate(probe["program"][section]):
            if row["id"] in ids:
                expected = next(v for v in emitted.values() if v["id"] == row["id"])
                probe["program"][section][i] = expected
    probe = normalize(probe, lineage, block["updated_by"])
    for section in ("components", "wires"):
        actual = sorted((v for v in lineage["program"][section] if v["id"] in ids), key=lambda v:v["id"])
        expected = sorted((v for v in probe["program"][section] if v["id"] in ids), key=lambda v:v["id"])
        if actual != expected:
            raise TemplateError("回顾职责含无法无损记录的人工图修改，请保留实例编辑")
    portable = json.dumps({"body": draft, "parameters": specs}, ensure_ascii=False)
    identities = {lineage["lineage_id"], *(v["id"] for v in lineage["nodes"]),
                  *(v["id"] for v in lineage["function_blocks"]),
                  *(v["id"] for s in ("components", "wires") for v in lineage["program"][s])}
    if any(identity in portable for identity in identities):
        raise TemplateError("职责正文仍含实例引用，不能保存为可移植模板")
    return {"kind":"structure", "category":"structure", "title":block["title"],
            "description":duty["description"], "targets":["resident"], "parameters":specs, "body":draft}
