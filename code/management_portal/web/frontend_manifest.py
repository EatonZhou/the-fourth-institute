"""What the installed features add to the shared parts of Portal pages.

Every Portal page with the site navigation carries the manifest as
``window.__PORTAL_FRONTEND__``, set before the page's scripts run:

``navigation``
    The features' site navigation entries (``web.navigation``).
``resource_sections``
    Initial catalog sections from installed declarations, before the live type read.
``workbenches``
    The built-in workbenches by name, with ``title`` and ``path``;
    ``initialize`` marks the features' business workbenches
    (``workbench.builtin``), whose pages initialize their entry when opened.
"""
from __future__ import annotations

from management_common.feature_contributions import contributions

import json
import re
from functools import cache
from urllib.parse import urlsplit

from management_portal.web import frontend_assets

_NAVIGATION_SCRIPTS = (b"/static/portal_nav.js", b"/static/portal_shell.mjs", b"/static/workbenches_entry.mjs")

CORE_BUILTINS = {
    "development": {"title": "Portal 开发投影", "path": "/development", "description": "Portal 的架构、阶段进展与未来方向工作台"},
    "studio": {"title": "投影工坊", "path": "/workbenches?panel=studio", "description": "Workbenches 中由普通 Lineage 提供的 AI 页面生成模块"},
}


_FEATURE_PAGE = re.compile(rb'<script type="module" data-portal-feature-page="([a-z0-9_]+)"( data-portal-navigation)?( blocking="render")?></script>')


def expand_feature_pages(data: bytes) -> bytes:
    return _FEATURE_PAGE.sub(lambda m: frontend_assets.catalog().page_entry(m[1].decode(), navigation=bool(m[2]), render_blocking=bool(m[3])).encode(), data)


def uses_navigation(data: bytes) -> bool:
    return b"data-portal-navigation " in data or any(source in data for source in _NAVIGATION_SCRIPTS)


@cache
def builtins() -> dict[str, dict]:
    """Core page entries plus installed features, shared with the Workbench store."""
    found = dict(CORE_BUILTINS)
    for _feature, builtin in contributions("workbench.builtin"):
        found[builtin["name"]] = {key: builtin[key] for key in ("title", "path", "description")}
    return found


def _resource_sections() -> list[dict]:
    from management_common.resource.identity import get_resource_type_registry
    from management_portal.resources.resource_types import deployed_units

    units = deployed_units()
    sections = {}
    for declaration in get_resource_type_registry().declarations.values():
        section = declaration["catalog_section"]
        if not section or declaration["unit"] not in units or not declaration["enabled_by_default"]:
            continue
        if section not in sections or declaration["catalog_order"] < sections[section]["catalog_order"]:
            sections[section] = {key: declaration[key] for key in ("catalog_section", "catalog_order", "title")}
    return list(sections.values())


@cache
def manifest() -> dict:
    from management_common.distribution.features import included_features

    return {
        "distribution_features": included_features(),
        "resource_sections": _resource_sections(),
        "modules": frontend_assets.catalog().named_modules(),
        "navigation": [dict(entry) for _feature, entries in contributions("web.navigation")
                       for entry in entries],
        "workbenches": {name: {"title": item["title"], "path": item["path"], "initialize": name not in CORE_BUILTINS}
                        for name, item in builtins().items()},
    }


@cache
def _script() -> bytes:
    payload = json.dumps(manifest(), ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return b"<script>window.__PORTAL_FRONTEND__=Object.freeze(" + payload.encode("ascii") + b");</script>"


def declare_workbench_entry(data: bytes, request_path: str) -> bytes:
    """Install the projection entry only on pages declared by installed workbenches."""
    path = urlsplit(request_path).path.rstrip("/")
    if (not uses_navigation(data)
            or not any(item["initialize"] and urlsplit(item["path"]).path.rstrip("/") == path
                       for item in manifest()["workbenches"].values())):
        return data
    entry = b'<script type="module" src="/static/portal_projections.mjs"></script>'
    return data if entry in data else data.replace(b"</head>", entry + b"</head>", 1)


def inject(data: bytes) -> bytes:
    """Add the manifest to the head of a Portal page that loads the site navigation."""
    if not uses_navigation(data) or b"window.__PORTAL_FRONTEND__=" in data:
        return data
    head = re.search(rb"<head\b[^>]*>", data, re.IGNORECASE)
    if head is None:
        return data
    return data[:head.end()] + _script() + data[head.end():]
