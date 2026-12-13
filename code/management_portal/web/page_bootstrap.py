"""Early, dependency-free recovery for Portal document initialization."""

from functools import lru_cache
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path, PureWindowsPath
import re


_SCRIPT = (Path(__file__).parents[2] / 'management_portal/static/portal_page_boot.js')
_SITE_SCRIPT = (Path(__file__).parents[2] / 'management_portal/static/portal_site.js')


@lru_cache(maxsize=1)
def _site_source(mtime_ns: int, size: int) -> bytes:
    return _SITE_SCRIPT.read_bytes()


class _SiteAttributes(HTMLParser):
    def handle_starttag(self, tag, attributes):
        self.attributes = dict(attributes)


def _public_paths(instance=None) -> dict[str, str]:
    """Project only the native file-preview roots from deployment owners."""
    from management_common.instance.manifest import AREAS, current_instance
    instance = instance or current_instance()
    return {**{area: instance.area(area).as_posix() for area in AREAS},
            "test_results_root": (instance.directory("cache") / "test-results").as_posix()}


def inject_site_name(data: bytes) -> bytes:
    """Brand explicitly marked Portal documents, including anonymous pages."""
    if b"data-portal-site-title" not in data or b'id="portalSiteScript"' in data:
        return data
    head = re.search(rb"<head\b[^>]*>", data, re.IGNORECASE)
    if head is None:
        return data
    from management_common.instance.manifest import current_instance
    from management_common.site.config import site_name, browser_storage_namespace

    instance = current_instance()
    name = site_name(instance=instance)

    def render_field(match):
        opening, tag, _, closing = match.groups()
        if "data-portal-site-title" not in opening and "data-portal-site-name" not in opening:
            return match.group(0)
        attributes = _SiteAttributes()
        attributes.feed(opening)
        attrs = attributes.attributes
        if tag == "title" and "data-portal-site-title" in attrs:
            separator = attrs.get("data-portal-site-separator", " — ")
            prefix = separator.join(json.loads(attrs["data-portal-site-title"]))
            value = prefix + separator + name if prefix else name
        elif "data-portal-site-name" in attrs:
            value = name
        else:
            return match.group(0)
        return opening + escape(value) + closing

    # Only dedicated plain-text fields are replaced; resource titles and user
    # content never undergo a document-wide product-name substitution.
    rendered = re.sub(r"(<(title|a|span)\b[^>]*>)([^<]*)(</\2>)", render_field, data.decode("utf-8"))
    data = rendered.encode("utf-8")
    config = json.dumps({
        "site_name": name, "paths": _public_paths(instance),
        "storage_namespace": browser_storage_namespace(instance=instance),
    }, ensure_ascii=True)
    for character, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        config = config.replace(character, escaped)
    config = config.encode("ascii")
    from . import frontend_assets
    publication = frontend_assets.current_publication()
    if publication:
        source = publication.inline["static/portal_site.js"]
    else:
        stat = _SITE_SCRIPT.stat()
        source = _site_source(stat.st_mtime_ns, stat.st_size)
    source = source.replace(b"</script", b"<\\/script")
    script = b'<script id="portalSiteScript">' + source + b"(" + config + b");</script>"
    return data[:head.end()] + script + data[head.end():]


class _BootManifest(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets = []
        self.checks = []
        self.has_navigation = False

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        url = attrs.get("src") if tag == "script" else (
            attrs.get("href") if tag == "link" and attrs.get("rel") == "stylesheet" else None
        )
        if url and url.startswith("/static/"):
            self.assets.append(url)
        if "data-portal-site-header" in attrs:
            self.has_navigation = True
        if attrs.get("data-portal-boot-required") and attrs.get("id"):
            self.checks.append({"id": attrs["id"], "label": attrs["data-portal-boot-required"]})


@lru_cache(maxsize=1)
def _boot_source(mtime_ns: int, size: int) -> bytes:
    return _SCRIPT.read_bytes()


def inject_page_bootstrap(data: bytes) -> bytes:
    """Brand marked documents; add recovery only to application shells."""
    data = inject_site_name(data)
    if b"/static/portal_theme.js" not in data or b'id="portalPageBootScript"' in data:
        return data
    head = re.search(rb"<head\b[^>]*>", data, re.IGNORECASE)
    if head is None:
        return data
    manifest = _BootManifest()
    manifest.feed(data.decode("utf-8"))
    if not manifest.has_navigation and not manifest.checks:
        return data
    config = json.dumps({
        "assets": list(dict.fromkeys(manifest.assets)),
        "checks": manifest.checks,
        "navigation": manifest.has_navigation,
    }, ensure_ascii=True).replace("<", "\\u003c").encode("ascii")
    from . import frontend_assets
    publication = frontend_assets.current_publication()
    if publication:
        source = publication.inline["static/portal_page_boot.js"]
    else:
        stat = _SCRIPT.stat()
        source = _boot_source(stat.st_mtime_ns, stat.st_size)
    source = source.replace(b"</script", b"<\\/script")
    script = b'<script id="portalPageBootScript">(' + source + b")(" + config + b");</script>"
    return data[:head.end()] + script + data[head.end():]
