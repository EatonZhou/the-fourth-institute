"""Read model IDs from the provider's catalog without issuing a generation request."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

from ...accounts.observation import urlopen
from .. import model_api_store
from ..ai_provider_registry import AIProviderRegistry
from .kinds import KINDS

MAX_PAGE_BYTES = 2_000_000


class CatalogUnavailable(ValueError):
    pass


def merge_models(entry, discovered):
    """Preserve local choices and stable ordering, including explicit empty effort lists."""
    models = {model["id"]: model for model in entry.get("models") or []}
    default = entry.get("default_model")
    if default and default not in models:
        # A default-only registration must still offer its original model.
        models[default] = {"id": default}
    for model in discovered:
        model_id = model["id"]
        models[model_id] = {**model, **models.get(model_id, {})}
    return list(models.values())


def sync_catalog(entry, version):
    """Only commit a complete response for the registration that made the request."""
    key = AIProviderRegistry().configured_secret(entry)
    if model_api_store.api_version(entry["id"]) != version:
        return False
    catalog = discover_catalog(entry, key)
    models = merge_models(entry, catalog["models"])
    if models == entry.get("models"):
        return False
    return model_api_store.update_api(
        entry["id"], {"models": models}, "execution:catalog-sync", expected_version=version,
    ) is not None


def sync_candidates():
    for entry, version in model_api_store.apis():
        if AIProviderRegistry.is_enabled(entry) and entry.get("kind") in KINDS:
            yield entry, version


def discover_catalog(entry, key):
    base = AIProviderRegistry.base_url(entry)
    anthropic = entry.get("kind") == "anthropic_messages"
    if anthropic:
        base, auth = AIProviderRegistry.harness_endpoint(entry, "anthropic_messages")
        base += "/v1"
    parsed = urlsplit(base)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise CatalogUnavailable("invalid_url")
    headers = AIProviderRegistry.headers(entry.get("provider", ""), key, entry)
    if anthropic:
        headers = AIProviderRegistry.messages_headers(headers, key, auth)
    endpoint = base + "/models"
    url = endpoint
    ids = {}
    default = None
    cursors = set()
    for _ in range(32):
        try:
            with urlopen(Request(url, headers=headers), timeout=8, follow_redirects=False,
                         read_limit=MAX_PAGE_BYTES + 1) as response:
                raw = response.read(MAX_PAGE_BYTES + 1)
            if len(raw) > MAX_PAGE_BYTES:
                raise CatalogUnavailable("invalid_catalog")
            page = json.loads(raw)
        except HTTPError as exc:
            exc.close()
            raise CatalogUnavailable("auth_failed" if exc.code in (401, 403) else "unavailable") from None
        except (URLError, OSError, UnicodeError, json.JSONDecodeError):
            raise CatalogUnavailable("unavailable") from None
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise CatalogUnavailable("invalid_catalog")
        for model in page["data"]:
            if isinstance(model, dict) and isinstance(model.get("id"), str) and model["id"].strip():
                model_id = model["id"].strip()
                metadata = ids.setdefault(model_id, {"id": model_id})
                for field in ("context_window", "max_output_tokens"):
                    value = model.get(field)
                    if type(value) is int and value > 0:
                        metadata[field] = value
                for field in ("supported_parameters", "reasoning_efforts"):
                    value = model.get(field)
                    if isinstance(value, list) and all(isinstance(s, str) and s.strip() for s in value):
                        metadata[field] = value
        if isinstance(page.get("default_model"), str):
            default = page["default_model"]
        if not page.get("has_more"):
            if not ids:
                raise CatalogUnavailable("empty_catalog")
            if default not in ids:
                default = next(iter(ids)) if len(ids) == 1 else ""
            return {"models": list(ids.values()), "default_model": default}
        cursor = page.get("last_id")
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            break
        cursors.add(cursor)
        url = endpoint + "?" + urlencode({"after_id" if anthropic else "after": cursor})
    raise CatalogUnavailable("invalid_catalog")
