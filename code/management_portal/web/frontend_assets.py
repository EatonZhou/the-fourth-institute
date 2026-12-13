"""Frontend contributions owned by installed features and core URL resolution."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from html import escape
import os
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG
from urllib.parse import unquote

from management_common.distribution.feature_manifest import Frontend


ROOT = Path(__file__).resolve().parents[2] / "management_portal"

# Core pages declare stable names in their templates; this registry owns the
# actual entry URLs used by both native module delivery and legacy bridges.
CORE_PAGE_MODULES = {
    "chat-workspace": "portal_chat_workspace.mjs",
    "password-recovery": "portal_password_recovery.mjs",
}


def _name(value: str) -> str:
    if not value or "\\" in value or "\x00" in value or any(
        part in {"", ".", ".."} for part in value.split("/")
    ):
        raise ValueError(f"Invalid frontend resource name: {value!r}")
    return value


def _existing(root: Path, name: str) -> Path | None:
    root = root.resolve()
    path = (root / name).resolve()
    if path.is_relative_to(root) and path.is_file():
        return path
    return None


def published_file(root: Path, relative: str, name: str) -> Path | None:
    """Check an indexed file beneath the installed code root, not its host ancestors."""
    try:
        parts = _name(relative).split("/")
        owner = len(parts) - len(_name(name).split("/"))
        if owner <= 0 or "/".join(parts[owner:]) != name:
            return None
        path = root
        for index, part in enumerate(parts):
            path = path / part
            mode = path.lstat().st_mode
            if S_ISLNK(mode):
                # An asset can link inside its own module. Its owner directory
                # cannot be redirected to an unrelated tree after publication.
                if index < owner:
                    return None
                return _existing(root.joinpath(*parts[:owner]), name)
            if index == len(parts) - 1:
                return path if S_ISREG(mode) else None
            if not S_ISDIR(mode):
                return None
    except (OSError, ValueError, RuntimeError):
        return None
    return None


class Catalog:
    def __init__(self, root: Path, installed: dict[str, Frontend]):
        self.root = root
        self.installed = installed
        self.features = {key: root / "features" / key for key in installed}
        self.static_roots = (root / "static", *(base / "static" for base in self.features.values()))
        self.template_roots = (root / "web" / "templates", *(base / "templates" for base in self.features.values()))
        self._verify_unique(self.static_roots, "static URL")
        self._verify_unique(self.template_roots, "template", extra=root.glob("*.html"))
        self.named_modules()
        for key, part in installed.items():
            folder = self.features[key]
            for name in (*part.public_static, *part.named_modules.values(), *(name for page in part.page_modules.values() for name in page)):
                if not _existing(folder / "static", _name(name)):
                    raise ValueError(f"Feature {key} references missing static asset {name}")
            for name in part.home_panels:
                if not _existing(folder / "templates", _name(name)):
                    raise ValueError(f"Feature {key} references missing template {name}")

    @staticmethod
    def _verify_unique(roots: tuple[Path, ...], label: str, *, extra=()) -> None:
        seen = {file.name.casefold(): file for file in extra if file.is_file()}
        for root in roots:
            for file in sorted(root.rglob("*")):
                if not file.is_file():
                    continue
                name = file.relative_to(root).as_posix()
                key = name.casefold()
                if key in seen:
                    raise ValueError(f"Duplicate {label} {name}: {seen[key]} and {file}")
                seen[key] = file

    def static_candidates(self) -> dict[str, list[Path]] | None:
        """Index only first path components, for the lifetime of one document."""
        candidates: dict[str, list[Path]] = {}
        for root in self.static_roots:
            try:
                names = os.listdir(root)
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError:
                # A directory can allow lookup without allowing enumeration.
                # Preserve ordinary resolution in that case.
                return None
            for name in {entry.casefold() for entry in names}:
                candidates.setdefault(name, []).append(root)
        return candidates

    def static(self, url: str, *, candidates: dict[str, list[Path]] | None = None) -> Path | None:
        if not url.startswith("/static/"):
            return None
        try:
            name = _name(unquote(url.removeprefix("/static/")))
        except ValueError:
            return None
        found = None
        first = name.partition("/")[0]
        roots = candidates.get(first.casefold(), ()) if candidates is not None else self.static_roots
        for root in roots:
            if candidates is None and not os.path.lexists(root / first):
                continue
            if path := _existing(root, name):
                if found is not None:
                    raise ValueError(f"Duplicate static URL {name}: {found} and {path}")
                found = path
        return found

    def template(self, name: str) -> Path:
        name = _name(name)
        found = []
        for root in self.template_roots:
            if path := _existing(root, name):
                found.append(path)
        # The final C relocation puts core documents into web/templates.
        if "/" not in name and (root_page := _existing(self.root, name)):
            found.append(root_page)
        if not found:
            raise FileNotFoundError(name)
        if len(found) > 1:
            raise ValueError(f"Duplicate template {name}: {found}")
        return found[0]

    def public_paths(self) -> tuple[str, ...]:
        return tuple("/static/" + name for part in self.installed.values() for name in part.public_static)

    def named_modules(self) -> dict[str, str]:
        entries = {key: "/static/" + name for key, name in CORE_PAGE_MODULES.items()}
        for part in self.installed.values():
            for key, name in part.named_modules.items():
                if key in entries:
                    raise ValueError(f"Duplicate browser module key: {key}")
                entries[key] = "/static/" + name
        return entries

    def home_panels(self) -> tuple[Path, ...]:
        return tuple(self.template(name) for part in self.installed.values() for name in part.home_panels)

    def page_entry(self, page: str, *, navigation: bool, render_blocking: bool = False) -> str:
        modules = dict.fromkeys(name for part in self.installed.values()
                                for name in part.page_modules.get(page, ()))
        if not modules:
            raise KeyError(f"No installed frontend owns page {page!r}")
        marker = " data-portal-navigation" if navigation else ""
        if render_blocking:
            marker += ' blocking="render"'
        return "\n".join(f'<script type="module"{marker} src="/static/{escape(name, quote=True)}"></script>'
                         for name in modules)


@cache
def catalog(root: Path = ROOT) -> Catalog:
    """Discover frontend sections in the same feature.py files the C registry owns."""
    installed = {}
    # Alternate roots are supplied by the template server and its tests. The
    # live package registry is used only for the running source tree.
    if root.resolve() == ROOT.resolve():
        from management_common.feature_contributions import contributions

        installed = {key: feature.frontend for key, feature in contributions("features.manifest")
                     if (root / "features" / key).is_dir()}
    return Catalog(root, installed)


_bound = ContextVar('portal_document_publication', default=None)


@contextmanager
def bind_publication(reader):
    """Bind a lazy reader for one request or a single snapshot during preparation."""
    token = _bound.set(reader)
    try:
        yield
    finally:
        _bound.reset(token)


def current_publication():
    reader = _bound.get()
    return reader() if reader else None


def template(name: str) -> bytes:
    publication = current_publication()
    if publication is None:
        return catalog().template(name).read_bytes()
    path = publication.pages.get(name)
    if path is None:
        raise FileNotFoundError(name)
    return publication.templates[path]
