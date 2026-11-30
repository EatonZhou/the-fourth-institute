"""Browser compatibility units: groups of files that reach Release together.

A browser runtime split across an HTML shell and several scripts works only
when all of its files come from one revision. A publication that selects any
member of a unit therefore publishes the whole unit; files of the unit that
did not change add nothing to the commit.
"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from html.parser import HTMLParser
import json
import posixpath
import re
from pathlib import Path, PurePosixPath
from typing import Iterable
from urllib.parse import unquote, urlsplit

from management_common.distribution.feature_manifest import installed_features
from management_portal.web import script_groups
from scripts.build_portal_module_graph import EDGE


def script_group_unit(root: Path, group: str) -> tuple[str, ...]:
    static = root / 'management_portal/static'
    if not (static / script_groups.entrypoint(group)).is_file():
        return ()
    bridges, modules = script_groups.assets(group, static)
    return (
        *(f'management_portal{url}' for url in bridges),
        *(f'management_portal/static/{name}' for name in modules),
    )


_CLASSIC_BRIDGE = re.compile(rb'^// @classic(?: [\w$]+)?\r?$', re.MULTILINE)


def _relative(name):
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or '..' in path.parts or '\\' in name:
        raise ValueError(f'Invalid release path {name!r}')
    return path


def _declaration(owner):
    path = owner / 'release_units.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


class _NativeAssets:
    def __init__(self, root, features, declarations):
        self.root = root
        portal = root / 'management_portal'
        owners = [portal / 'features' / f.key for f in features]
        self.mounts = (portal / 'static', *(owner / 'static' for owner in owners))
        self.module_mounts = (*self.mounts, *(owner / 'page' for owner in owners if (owner / 'page').is_dir()))
        self.stable = {name for declaration in declarations
                       for key in ('public_entries', 'stable_imports') for name in declaration.get(key, ())}

    def unit(self, *entries, leaf_root=None):
        paths = {}

        def visit(name):
            rel = _relative(name)
            path = next((base / rel for base in self.module_mounts if (base / rel).is_file()), None)
            if path is None or path in paths or (name in self.stable and name not in entries):
                return
            source = path.read_bytes()
            local_leaf = leaf_root is not None and path.is_relative_to(leaf_root)
            if path.suffix == '.js' and not local_leaf and name not in entries and not re.search(rb'(?m)^(?:import|export) ', source):
                return
            paths[path] = None
            for edge in EDGE.findall(source):
                url = edge.decode('utf-8')
                if url.startswith('/static/'):
                    visit(url.removeprefix('/static/'))
                else:
                    visit(posixpath.normpath(posixpath.join(rel.parent.as_posix(), url)))
            bridge = path.with_suffix('.js')
            if path.suffix == '.mjs' and _CLASSIC_BRIDGE.search(source) and bridge.is_file():
                paths[bridge] = None

        for name in entries:
            visit(name)
        return tuple(path.relative_to(self.root).as_posix() for path in paths)


class _TemplateAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = []
        self.feature_pages = []
        self.marker = ''

    def handle_comment(self, value):
        self.marker = value.strip()

    def handle_starttag(self, tag, attrs):
        marker, self.marker = self.marker, ''
        if tag not in ('script', 'link'):
            return
        attrs = dict(attrs)
        if page := attrs.get('data-portal-feature-page'):
            self.feature_pages.append(page)
        url = attrs.get('src' if tag == 'script' else 'href') or ''
        if url.startswith('/static/') and marker != 'release-independent':
            name = unquote(urlsplit(url).path.removeprefix('/static/'))
            self.assets.append((name, marker == 'release-peer', attrs.get('type') == 'module'))


@lru_cache(maxsize=128)
def _template_assets(html):
    parser = _TemplateAssets()
    parser.feed(html)
    parser.close()
    return parser.assets, parser.feature_pages


def _page_unit(graph, document, feature_static, page_modules):
    files = {document.relative_to(graph.root).as_posix()}
    assets, pages = _template_assets(document.read_text(encoding='utf-8'))
    for name, coupled, module in assets:
        rel = _relative(name)
        if feature_static is not None and (feature_static / rel).is_file():
            path = feature_static / rel
        elif coupled:
            path = next((base / rel for base in graph.mounts if (base / rel).is_file()), graph.mounts[0] / rel)
        else:
            continue
        files.add(path.relative_to(graph.root).as_posix())
        if module or path.suffix == '.mjs':
            files.update(graph.unit(name, leaf_root=feature_static))
    for page in pages:
        for manifest, entries in page_modules[page]:
            files.add(manifest.relative_to(graph.root).as_posix())
            files.update(graph.unit(*entries, leaf_root=manifest.parent / 'static'))
    return tuple(sorted(files))


def release_units(root: Path) -> tuple[tuple[str, ...], ...]:
    """Read the selected tree. HTML owns page peers, static imports own module
    peers. Explicit shared group names join owners across runtime boundaries.
    Public entries have their own unit and are stable imports in other units.
    """
    portal = root / 'management_portal'
    web = portal / 'web'
    features = installed_features(portal / 'features')
    owners = [portal / 'features' / feature.key for feature in features]
    declarations = {owner: _declaration(owner) for owner in (web, *owners)}
    graph = _NativeAssets(root, features, declarations.values())
    pages = [(page, None) for page in sorted((web / 'templates').rglob('*.html'))]
    pages.extend((page, None) for page in sorted((root / 'knowledge_board_lan').glob('*.html')))
    page_modules = defaultdict(list)
    units = []
    for feature, owner in zip(features, owners):
        pages.extend((page, owner / 'static') for page in sorted((owner / 'templates').rglob('*.html')))
        manifest = owner / 'feature.py'
        for page, entries in feature.frontend.page_modules.items():
            page_modules[page].append((manifest, entries))
        for entry in feature.frontend.named_modules.values():
            units.append((manifest.relative_to(root).as_posix(), *graph.unit(entry, leaf_root=owner / 'static')))

    # Only bridge-producing legacy entry points co-version the whole classic group.
    for group in script_groups.groups():
        entry = graph.mounts[0] / script_groups.entrypoint(group)
        if entry.is_file() and _CLASSIC_BRIDGE.search(entry.read_bytes()):
            units.append(script_group_unit(root, group))

    modules_by_page = dict(page_modules)
    units.extend(_page_unit(graph, page, local, modules_by_page) for page, local in pages)
    groups = defaultdict(set)
    for owner, declaration in declarations.items():
        for name in (*declaration.get('standalone_entries', ()), *declaration.get('public_entries', ())):
            units.append(graph.unit(name))
        for key, edges in declaration.get('groups', {}).items():
            members = groups[key if key.startswith('shared:') else (owner, key)]
            members.update(_relative(name).as_posix() for name in edges.get('files', ()))
            members.update(graph.unit(*edges.get('entries', ())))
    units.extend(tuple(sorted(members)) for members in groups.values())
    return tuple(unit for unit in units if unit)


def expand_release_unit_paths(paths: Iterable[str], root: Path,
                              units: Iterable[tuple[str, ...]] | None = None) -> tuple[str, ...]:
    """Close the selected source paths over every unit one of them belongs to.

    Units can share files, so the closure repeats until no unit adds a file.
    Only members present under ``root`` are added; a member removed from the
    source does not block the others.
    """
    expanded = {PurePosixPath(path).as_posix().rstrip('/') for path in paths}
    units = tuple(release_units(root) if units is None else units)
    grown = True
    while grown:
        grown = False
        for unit in units:
            if any(member == selected or member.startswith(selected + '/')
                   for selected in expanded for member in unit):
                added = {member for member in unit if (root / member).is_file()} - expanded
                expanded |= added
                grown = grown or bool(added)
    return tuple(sorted(expanded))
