"""Read model IDs from the provider's catalog without issuing a generation request."""
import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

from management_common.loopback_http import urlopen

from ..ai_provider_registry import AIProviderRegistry


class CatalogUnavailable(ValueError):
    pass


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
            with urlopen(Request(url, headers=headers), timeout=8, follow_redirects=False) as response:
                raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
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
