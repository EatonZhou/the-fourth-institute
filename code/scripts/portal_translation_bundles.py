"""Language/owner catalogs. Public pages use the strings in their source closure."""
from __future__ import annotations
import hashlib
import html
import json
from pathlib import Path
import re

from management_portal.web.localization import catalog_paths, merge_catalogs
from management_portal.web.script_groups import expand_document


def prune(root: Path, expected, *, check: bool) -> None:
    # This directory contains only build outputs. Removed features must not
    # survive a rebuild of an existing staging tree as orphaned dictionaries.
    directory = root / 'management_portal/static/translations'
    for path in directory.glob('*.js'):
        if path not in expected:
            if check:
                raise ValueError(f'Stale translation bundle: {path.name}')
            path.unlink()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).replace('<', '\\u003c').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')


def outputs(root: Path) -> dict[Path, bytes]:
    portal = root / 'management_portal'
    paths = catalog_paths()
    merged, conflicts = merge_catalogs(paths)
    if conflicts:
        raise ValueError(f'Conflicting translation: {conflicts[0]}')
    scopes = {'core': json.loads(paths[0].read_text())}
    assets = {}
    for path in paths[1:]:
        scope = path.parent.name
        scopes[scope] = json.loads(path.read_text())
        for source in (path.parent / 'static').rglob('*'):
            if source.is_file(): assets['/static/' + source.relative_to(path.parent/'static').as_posix()] = scope
    public = []
    visited = set()
    def visit(path):
        if not path.is_file() or path in visited: return
        visited.add(path)
        text = path.read_text(encoding='utf-8')
        if path.suffix == '.html':
            text = expand_document(text)
        public.append(html.unescape(text))
        for name in re.findall(r'(?:import|export)\s+(?:[^;\n]+?from\s+)?[\'"](\./[^\'"]+)[\'"]', text):
            visit(path.parent / name)
        for name in re.findall(r'(?:src|href)=[\'"]/static/([^\'"?]+)', text):
            if name.endswith(('.js', '.mjs')): visit(portal/'static'/name)
    for name in ('login', 'login_verify', 'forgot_password', 'reset_password', 'join', 'user_guide'):
        visit(portal/'web/templates'/f'{name}.html')
    # Catalog fragments in HTML/tagged templates retain literal segments. Include
    # a key conservatively when every literal segment occurs in this closure.
    text = '\n'.join(public)
    def used(key):
        parts = [part for part in re.split(r'\{p\d+\}', key) if part]
        return bool(parts) and all(part in text or json.dumps(part, ensure_ascii=False)[1:-1] in text for part in parts)
    scopes['public'] = {key: value for key, value in merged.items() if used(key)}
    result, manifest = {}, {'catalogs': {}, 'assets': assets}
    for scope, entries in scopes.items():
        manifest['catalogs'][scope] = {}
        for lang in ('zh-CN', 'en'):
            values = {key: value[lang] for key, value in entries.items() if value[lang] != key}
            payload = encode(values)
            digest = hashlib.sha256(payload.encode()).hexdigest()[:20]
            url = f'/static/translations/{scope}.{lang}.{digest}.js'
            data = f'PortalTranslationLoader.accept({encode(url)},{encode(lang)},{payload});\n'.encode()
            result[portal / url.removeprefix('/')] = data
            manifest['catalogs'][scope][lang] = url
    result[portal/'static/portal_translation_manifest.js'] = ('window.__PORTAL_TRANSLATION_MANIFEST__ = '+encode(manifest)+';\n').encode()
    result[portal/'static/portal_translation_manifest.json'] = encode(manifest).encode()
    return result
