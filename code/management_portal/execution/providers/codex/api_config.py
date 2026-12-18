"""Render Codex account configuration for registered and isolated candidate runtimes."""
from __future__ import annotations

import datetime as _datetime
import json
import re
from typing import Any

from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry

PROTOCOL = "openai_responses"
PROVIDER_ID = "portal_api"


def managed_config(entry: dict[str, Any]) -> dict[str, Any]:
    from management_portal.execution.providers.model_api_wire import upstream
    converted = upstream(entry, PROTOCOL) != PROTOCOL
    # The process owner injects its ephemeral local endpoint and capability.
    # A standalone CLI using this file must fail closed after the host exits.
    base_url = "http://127.0.0.1:1/v1" if converted else AIProviderRegistry.harness_endpoint(entry, PROTOCOL)[0]
    # The display label is editable while the server is running.
    provider: dict[str, Any] = {"name": str(entry.get("id") or PROVIDER_ID), "base_url": base_url,
                                "wire_api": "responses", "requires_openai_auth": not converted}
    if converted:
        provider["env_key"] = "TFI_MODEL_BRIDGE_TOKEN"
    headers = {str(name): str(value).strip() for name, value in (entry.get("default_headers") or {}).items()
               if str(value or "").strip()}
    if headers and not converted:
        provider["http_headers"] = headers
    if entry.get("max_retries") is not None:
        provider["request_max_retries"] = int(entry["max_retries"])
    if entry.get("timeout_s"):
        provider["stream_idle_timeout_ms"] = int(float(entry["timeout_s"]) * 1000)
    return {
        "model_provider": PROVIDER_ID, "model": str(entry.get("default_model") or ""),
        "forced_login_method": "api", "cli_auth_credentials_store": "file", "web_search": "disabled",
        "model_providers": {PROVIDER_ID: provider},
        "features": {"apps": False, "plugins": False, "memories": False},
        "analytics": {"enabled": False},
        "otel": {"exporter": "none", "metrics_exporter": "none", "trace_exporter": "none"},
    }


def merged_config(existing: dict[str, Any], managed: dict[str, Any]) -> dict[str, Any]:
    # Codex keeps its own settings (trusted projects…) in the same file.
    result = dict(existing)
    for key, value in managed.items():
        current = existing.get(key)
        result[key] = {**current, **value} if isinstance(value, dict) and isinstance(current, dict) else value
    return result


_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def _toml_key(name: str) -> str:
    return name if _BARE_KEY.fullmatch(name) else _toml_string(name)


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, (_datetime.datetime, _datetime.date, _datetime.time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_toml_key(str(k))} = {_toml_value(v)}" for k, v in value.items()) + "}"
    raise TypeError(f"Unsupported TOML value: {type(value).__name__}")


def render_toml(document: dict[str, Any]) -> str:
    def table(values: dict[str, Any], path: tuple[str, ...]) -> list[str]:
        scalars = [(key, value) for key, value in values.items() if not isinstance(value, dict)]
        tables = [(key, value) for key, value in values.items() if isinstance(value, dict)]
        lines = ["", "[" + ".".join(map(_toml_key, path)) + "]"] if path and (scalars or not tables) else []
        lines += [f"{_toml_key(str(key))} = {_toml_value(value)}" for key, value in scalars]
        for key, value in tables:
            lines += table(value, (*path, str(key)))
        return lines

    return "\n".join(table(document, ())).strip() + "\n"
