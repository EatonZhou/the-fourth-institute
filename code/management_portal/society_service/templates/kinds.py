"""The template kinds and the normalization every template goes through.

Kinds load on first use; ``store`` installs builtins in their normalized form.
"""
from __future__ import annotations

from copy import deepcopy

from . import values
from .normalization import normalize_template
from .registry import TemplateError, TemplateKind


_KINDS: dict[str, TemplateKind] = {}
_loaded = False


def register(kind: TemplateKind) -> None:
    if kind.key in _KINDS and _KINDS[kind.key] is not kind:
        raise TemplateError(f"模板模块重复注册：{kind.key}")
    _KINDS[kind.key] = kind


def _load() -> None:
    global _loaded
    if _loaded:
        return
    from . import familize, prompt, role, structure

    for module in (prompt, structure, familize, role):
        register(module.KIND)
    _loaded = True


def get(key: str) -> TemplateKind:
    _load()
    try:
        return _KINDS[key]
    except KeyError:
        raise TemplateError(f"未知模板模块：{key}") from None


def available() -> list[dict]:
    _load()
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
