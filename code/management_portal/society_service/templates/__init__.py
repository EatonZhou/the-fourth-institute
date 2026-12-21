"""Editable templates and their application to a Lineage."""

from __future__ import annotations

import math
from copy import deepcopy

from . import kinds, values
from .registry import ApplyContext, TemplateError
from ..lineage import aggregate as lineage_aggregate
from ..graph.script_candidate import reconcile, template_items
from .marketplace import describe as describe
from . import familize, prompt, role, structure


# Assemble the kinds here so snapshot storage can inspect registered slots
# without loading implementations that themselves read persisted recipes.
for _kind in (prompt.KIND, structure.KIND, familize.KIND, role.KIND):
    kinds.register(_kind)


def create_family(lineage_id, resident_ids, actor, *, template_id=None, **options):
    """Supply the saved recipe to Family assembly after its admission checks."""
    from . import store

    if not template_id:
        template_id = familize.TEMPLATE_ID
    return familize.familize(
        lineage_id, resident_ids, actor,
        load_template=lambda: store.get(template_id), **options,
    )


def list_templates(target_kind=None):
    from . import store

    if target_kind is not None and target_kind not in {
        "resident",
        "selection",
        "canvas",
    }:
        raise TemplateError("未知目标类型")
    from .marketplace import annotate
    return [
        describe(item, editor_graph=False)
        for item in annotate(store.all_templates())
        if target_kind is None or target_kind in item["targets"]
    ]


def get(template_id, version=None):
    from .marketplace import get_template

    return get_template(template_id, version)


def _prepare_creation(template, actor, from_selection):
    if from_selection is not None:
        from .structure import from_selection as capture

        if set(from_selection) - {"lineage_id", "element_ids"}:
            raise TemplateError("从选区新建模板只接受 lineage_id 和 element_ids")

        template = {
            **capture(
                from_selection["lineage_id"],
                from_selection["element_ids"],
                actor,
            ),
            **(template or {}),
        }
    template = deepcopy(template)
    template.pop("dependency_versions", None)
    reconcile(template_items(template), [], actor, key='key')
    return kinds.normalize(template)


def create_preview(template, actor, *, from_selection=None):
    return describe(_prepare_creation(template, actor, from_selection))


def create(template, actor, *, from_selection=None):
    from . import store

    normalized = _prepare_creation(template, actor, from_selection)
    return get(store.save(normalized, actor)["template_id"])


def _prepare_update(previous, changes, actor, refresh_dependencies=False):
    from . import store

    unknown = set(changes) - set(store.CONTENT)
    if unknown:
        raise TemplateError(f"不支持修改字段：{sorted(unknown)}")

    if changes.get("kind", previous["kind"]) != previous["kind"]:
        raise TemplateError("模板 kind 不可修改；请另存为副本")
    candidate = deepcopy({**previous, **changes})
    from .versions import references
    old, new = references(previous), references(candidate)
    candidate["dependency_versions"] = {
        k: v for k, v in previous.get("dependency_versions", {}).items()
        if not refresh_dependencies and k in new and old.get(k) == new[k] and v is not None
    }
    reconcile(template_items(candidate), template_items(previous), actor, key='key')
    return kinds.normalize(candidate)


def update_preview(template_id, changes, actor, *, base_version=None, refresh_dependencies=False):
    from . import store

    previous = store.get_persisted(template_id)
    if base_version is not None and str(previous["version"]) != str(base_version):
        raise TemplateError("模板已变化，请刷新后重试")
    return describe(_prepare_update(previous, changes, actor, refresh_dependencies))


def update(template_id, changes, actor, *, base_version=None, refresh_dependencies=False):
    from . import store

    store.save(
        {}, actor, template_id=template_id,
        base_version=base_version, transform=lambda previous: _prepare_update(previous, changes, actor, refresh_dependencies),
    )
    return get(template_id)


def delete(template_id, confirmed_reference_ids=None):
    from . import store

    store.delete(template_id, confirmed_reference_ids)
    return {"template_id": template_id}


def restore(template_id, actor):
    from . import store

    return describe(store.restore(template_id, actor))


def normalize_target(lineage_id, raw, actor):
    if not isinstance(raw, dict) or raw.get("kind") not in {
        "resident",
        "selection",
        "canvas",
    }:
        raise TemplateError("target 需要有效 kind")
    body = lineage_aggregate.read_lineage(lineage_id, actor=actor)
    members = {
        node["id"]
        for node in body.get("nodes", [])
        if node.get("resident_id") or str(node.get("id", "")).startswith("resident_")
    }
    target = {
        **raw,
        "resident_ids": list(dict.fromkeys(raw.get("resident_ids") or [])),
        "element_ids": list(dict.fromkeys(raw.get("element_ids") or [])),
    }
    blocks = {item["id"]: item for item in body.get("function_blocks", [])}

    def collect(identity, visited):
        if identity in visited:
            return
        visited.add(identity)
        if identity in members:
            target["resident_ids"].append(identity)
        elif identity in blocks:
            block = blocks[identity]
            facade = (block.get("family") or {}).get("facade")
            if facade:
                target["resident_ids"].append(facade)
            else:
                for element in block["elements"]:
                    collect(element["id"], visited)

    for identity in target["element_ids"]:
        collect(identity, set())
    target["resident_ids"] = list(dict.fromkeys(target["resident_ids"]))
    if set(target["resident_ids"]) - members:
        raise TemplateError("目标 Resident 不属于当前 Lineage")
    if target["kind"] == "resident" and len(target["resident_ids"]) != 1:
        raise TemplateError("resident 目标需要且只接受一个 Resident")
    if (
        target["kind"] == "selection"
        and not target["resident_ids"]
        and not target["element_ids"]
    ):
        raise TemplateError("选区不能为空")
    if target["kind"] == "canvas" and (target["resident_ids"] or target["element_ids"]):
        raise TemplateError("canvas 目标不接受元素")
    for axis in ("x", "y"):
        value = target.get(axis)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise TemplateError("目标坐标必须是有限数值")
    return target


def _application(
    lineage_id,
    template,
    target,
    actor,
    *,
    parameters=None,
    title="",
    resident_settings=None,
):
    template = kinds.normalize(template)
    target = normalize_target(lineage_id, target, actor)
    if target["kind"] not in template["targets"]:
        raise TemplateError("此模板不支持当前目标类型")
    kind = kinds.get(template["kind"])
    ctx = ApplyContext(
        lineage_id,
        template,
        values.parameters(kinds.application_parameters(template), parameters),
        target,
        actor,
        # A kind that names its result after the target gets no template title.
        title or ("" if getattr(kind, "titles_from_target", False) else template["title"]),
        resident_settings or {},
    )
    return kind, ctx


def apply(
    lineage_id, template_id, target, actor, *, parameters=None, title="",
    resident_settings=None, template_version=None,
):
    from . import store

    kind, ctx = _application(
        lineage_id, store.get_persisted(template_id, template_version), target, actor, parameters=parameters,
        title=title, resident_settings=resident_settings,
    )
    return kind.apply(ctx)


def apply_preview(
    lineage_id, template_id, target, actor, *, parameters=None, title="",
    resident_settings=None, template_version=None,
):
    from . import store

    kind, ctx = _application(
        lineage_id, store.get_persisted(template_id, template_version), target, actor, parameters=parameters,
        title=title, resident_settings=resident_settings,
    )
    if not hasattr(kind, "preview"):
        raise TemplateError("此模板不支持施加预览")
    return kind.preview(ctx)
