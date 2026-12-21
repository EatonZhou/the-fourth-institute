"""Template kind registry and normalization, independent of concrete kinds."""
from __future__ import annotations

from copy import deepcopy

from . import values
from .normalization import normalize_template
from .registry import TemplateError, TemplateKind


_KINDS: dict[str, TemplateKind] = {}


def register(kind: TemplateKind) -> None:
    if kind.key in _KINDS and _KINDS[kind.key] is not kind:
        raise TemplateError(f"模板模块重复注册：{kind.key}")
    _KINDS[kind.key] = kind


def get(key: str) -> TemplateKind:
    try:
        return _KINDS[key]
    except KeyError:
        raise TemplateError(f"未知模板模块：{key}") from None


def available() -> list[dict]:
    return [
        {
            "key": kind.key,
            "title": kind.title,
            "targets": list(kind.targets),
            "editor": kind.editor(),
        }
        for kind in _KINDS.values()
    ]


def application_parameters(template: dict) -> list[dict]:
    """The kind owns computed apply controls; stored recipe content stays intact."""
    kind = get(template["kind"])
    describe = getattr(kind, "application_parameters", None)
    return values.normalize_parameters(describe(template) if describe else template["parameters"])


def normalize(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise TemplateError("template 必须是对象")
    template = deepcopy(raw)
    kind = get(str(template.get("kind") or ""))
    return normalize_template(template, kind)
