"""Bind Release HTML to one complete set of private build outputs.

The only freshness probe is for the atomically installed module graph. Web
binds installed features to it at startup, and again on a static-only publish.
No request, identity or rendered user data belongs in a publication.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import json
import os
from pathlib import Path
from threading import Lock
from urllib.parse import unquote

from management_portal.web import frontend_assets


class Publication:
    def __init__(self, root: Path, graph: dict):
        self.root = root
        self.modules = graph['modules']
        inputs = graph['documents']
        self.files = inputs['files']
        self.inline = {name: value.encode() for name, value in inputs['inline'].items()}
        self.templates = {name: value.encode() for name, value in inputs['templates'].items()}
        catalog = frontend_assets.catalog(root)
        self.assets = self._index(self.files, catalog.static_roots)
        self.pages = self._index(self.templates, catalog.template_roots)
        from management_portal.web import http_static_files
        # Each cache is owned by this snapshot. Only static URL declarations
        # enter its keys, never the document or the request's query string.
        self.plan = lru_cache(maxsize=96)(
            lambda key: http_static_files._document_plan(key, self)
        )

    def _index(self, files, folders):
        prefixes = {folder.relative_to(self.root).as_posix() for folder in folders}
        result = {}
        for path in files:
            parts = path.split('/')
            split = 1 if parts[0] == 'static' else 2 if parts[0] == 'web' else 3
            if '/'.join(parts[:split]) not in prefixes:
                continue
            name = '/'.join(parts[split:])
            if name in result:
                raise ValueError(f'Duplicate frontend path: {name}')
            result[name] = path
        return result

    def asset_name(self, url):
        from management_portal.web import http_files, http_static_files

        if not url.startswith('/static/'):
            return None
        name = url.removeprefix('/static/')
        if url.startswith(http_static_files._PUBLIC_STATIC_PREFIXES):
            if name.startswith('assets/') and ('/' in name[7:] or not http_files._media_content_type(Path(name))):
                return None
            return 'static/' + name if self.assets.get(name) == 'static/' + name else None
        return self.assets.get(unquote(name))

    def prepare(self):
        from management_portal.web import http_documents, http_portal_pages

        for name, relative in self.pages.items():
            data = self.templates[relative]
            if name == 'index.html':
                self.home = data = http_portal_pages.assemble_home(
                    frontend_assets.catalog(self.root), lambda path: self.templates[path.relative_to(self.root).as_posix()],
                )
            if b'<head' in data:
                http_documents.prepare_static_page(data, self)


_bound = ContextVar('portal_document_publication', default=None)


class Publications:
    """One reader per Web process. The installer replaces the file, never edits it."""
    def __init__(self, root: Path):
        self.root = root
        self.path = root / 'web/module_graph.json'
        self.active = None
        self.lock = Lock()

    def current(self):
        stamp = _stamp(self.path.stat())
        active = self.active
        if active is not None and active[0] == stamp:
            return active[1]
        with self.lock:
            # Read metadata from the opened file to tolerate a publish
            # racing the initial probe. Never install a partial snapshot.
            with self.path.open('rb') as source:
                stamp = _stamp(os.fstat(source.fileno()))
                if self.active is not None and self.active[0] == stamp:
                    return self.active[1]
                publication = Publication(self.root, json.load(source))
            token = _bound.set(lambda: publication)
            try:
                publication.prepare()
            finally:
                _bound.reset(token)
            self.active = stamp, publication
            return publication


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


_release = None


def start():
    global _release
    from management_portal.web import http_instance
    if http_instance.deployment() == 'release':
        reader = Publications(frontend_assets.ROOT)
        reader.current()
        _release = reader


@contextmanager
def request():
    # API calls that never need a page or static asset perform no probe.
    if _release is None:
        yield
        return
    token = _bound.set(lru_cache(maxsize=1)(_release.current))
    try:
        yield
    finally:
        _bound.reset(token)


def current() -> Publication | None:
    reader = _bound.get()
    return reader() if reader else None


def template(name: str) -> bytes:
    publication = current()
    if publication is None:
        return frontend_assets.catalog().template(name).read_bytes()
    path = publication.pages.get(name)
    if path is None:
        raise FileNotFoundError(name)
    return publication.templates[path]
