"""Resolve legacy document assets from browser ES module entry points."""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
import json
from pathlib import Path
import re

from management_portal.web.frontend_assets import CORE_PAGE_MODULES


STATIC = Path(__file__).resolve().parents[1] / "static"
MARKER = "script-group"

_ENTRY_POINTS = {
    "portal-foundation": "portal_foundation.mjs",
    "portal-shell": "portal_shell.mjs",
    "portal-workbench": "portal_workbench.mjs",
    "portal-workspace-surface": "portal_workspace_surface.mjs",
    **CORE_PAGE_MODULES,
    "lineage-workbench": "lineage_workbench.mjs",
}

# These module entry points use single-line relative imports. Keep this subset
# deliberate so the release tool can walk the graph without a JS build runtime.
_IMPORT = re.compile(r'^import (?:(?:[A-Za-z_$][\w$]*|\{ [A-Za-z_$][\w$]* \}) from )?"\./([a-zA-Z0-9_]+\.m?js)";$')
_CLASSIC = re.compile(r"^// @classic(?: ([A-Za-z_$][\w$]*))?$")
_ELEMENT = re.compile(
    r'<script\b(?P<attributes>[^>]*?)\s+data-portal-script-group="(?P<group>[^"]+)"(?P<rest>[^>]*)>\s*</script>'
    r'|<script\s+src="(?P<loaded>/static/[^"]+)"\s*>\s*</script>'
)
_JSON_BLOCK = re.compile(r'(?P<open><script\b[^>]*\btype="application/json"[^>]*>)(?P<body>.*?)(?P<close></script>)', re.S)


def groups() -> tuple[str, ...]:
    return tuple(_ENTRY_POINTS)


def entrypoint(group: str) -> str:
    return _ENTRY_POINTS[group]


@lru_cache(maxsize=128)
def _inspect(source: str) -> tuple[tuple[str, ...], re.Match[str] | None]:
    imports = []
    classic = None
    for line in source.splitlines():
        if dependency := _IMPORT.fullmatch(line):
            imports.append(dependency[1])
        elif line.startswith("import "):
            raise ValueError(f"Unsupported Portal module import: {line}")
        elif marker := _CLASSIC.fullmatch(line):
            classic = marker
        elif line.startswith("export default "):
            break
    return tuple(imports), classic


def assets(group: str, root: Path = STATIC) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Classic bridge URLs and native filenames in dependency order."""
    try:
        entry = entrypoint(group)
    except KeyError:
        raise KeyError(f"no script group {group!r}") from None

    return entry_assets(entry, lambda name: root / name)


def entry_assets(entry: str, resolve: Callable[[str], Path | None]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Resolve classic dependencies across the static roots serving one entry."""
    legacy = {}
    modules = {}
    visiting = set()

    def visit(file: str) -> None:
        if file in visiting:
            raise ValueError(f"Cycle in {entry} module dependencies at {file}")
        if file in modules or file in legacy:
            return
        if file.endswith(".js"):
            legacy[file] = None
            return
        visiting.add(file)
        try:
            path = resolve(file)
            if path is None:
                raise FileNotFoundError(file)
            dependencies, classic = _inspect(path.read_text(encoding="utf-8"))
            for imported in dependencies:
                visit(imported)
            modules[file] = None
            if classic:
                legacy[Path(file).with_suffix(".js").name] = None
        finally:
            visiting.remove(file)

    visit(entry)
    return tuple("/static/" + file for file in legacy), tuple(modules)


def scripts(group: str) -> tuple[str, ...]:
    """Classic bridge scripts for existing HTML and route consumers."""
    return assets(group)[0]


def classic_source(source: str) -> str | None:
    """Render a classic bridge from the same factory and dependency imports."""
    _, marker = _inspect(source)
    if marker is None:
        return None
    header, separator, body = source.partition("\nexport default ")
    if not separator:
        raise ValueError("Classic bridge requires a default export")
    bindings = []
    for line in header.splitlines():
        if _IMPORT.fullmatch(line) and " from " in line:
            binding = line.removeprefix("import ").split(" from ", 1)[0].strip("{} ")
            bindings.append(f"  const {binding} = window.{binding};\n")
    export = f"window.{marker[1]} ??= " if marker[1] else ""
    if bindings:
        body = "(() => {\n" + "".join(bindings) + "\n" + export + body + "})();\n"
    else:
        body = export + body
    return "// Generated from the matching .mjs by build_portal_classic_scripts.py.\n" + body


def expand_document(text: str) -> str:
    """``text`` with each group a page names replaced by the group's scripts."""
    if MARKER not in text:
        return text

    loaded = set()

    def element(match: re.Match[str]) -> str:
        if match["loaded"]:
            loaded.add(match["loaded"])
            return match[0]
        line_start = text.rfind("\n", 0, match.start()) + 1
        indent = text[line_start:match.start()]
        separator = "\n" + (indent if not indent.strip() else "")
        attributes = match["attributes"] + match["rest"]
        group = match["group"]
        if attributes.strip() == 'type="module"':
            return f'<script type="module" src="/static/{entrypoint(group)}"></script>'
        sources = scripts(group)
        if not attributes.strip():
            pending = [source for source in sources if source not in loaded]
            loaded.update(pending)
            sources = pending
        return separator.join(f'<script{attributes} src="{source}"></script>' for source in sources)

    def asset_list(match: re.Match[str]) -> str:
        if MARKER not in match["body"]:
            return match[0]
        assets = json.loads(match["body"])
        listed = assets.get("scripts") if isinstance(assets, dict) else None
        if not isinstance(listed, list):
            return match[0]
        assets["scripts"] = [source for entry in listed for source in (
            scripts(entry[MARKER]) if isinstance(entry, dict) and MARKER in entry else (entry,))]
        return match["open"] + json.dumps(assets, indent=2).replace("</", "<\\/") + match["close"]

    return _JSON_BLOCK.sub(asset_list, _ELEMENT.sub(element, text))
