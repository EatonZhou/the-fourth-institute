"""Claude execution routes and their public capabilities.

The shared registry owns configuration parsing. This module owns Claude route
semantics; it never reads login credentials or writes execution/history state.
An existing DeepSeek route remains DeepSeek when a native route is registered.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry

NATIVE_KIND = "subscription_login"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def is_native(profile: dict[str, Any]) -> bool:
    return profile.get("kind") == NATIVE_KIND and profile.get("provider") == "claude"


def supports_entry(entry: dict[str, Any]) -> bool:
    return AIProviderRegistry.is_enabled(entry) and (
        is_native(entry) or "anthropic_messages" in AIProviderRegistry.compatible_harness_protocols(entry))


def is_declared(entry: dict[str, Any]) -> bool:
    """An API route whose Model API declares its Anthropic endpoint (any gateway, not only DeepSeek)."""
    legacy = entry.get("provider") == "deepseek" and not AIProviderRegistry.declares_protocols(entry)
    return not is_native(entry) and not legacy


def unqualified_route() -> str:
    """The route of a request that names none: an enabled subscription login, never a paid API.

    This is the rule `accounts.selection.select` applies to an unqualified request.
    """
    from management_portal.execution.accounts.registrations import registrations
    rows = sorted((row for row in registrations("claude") if row["enabled"] and row["kind"] == NATIVE_KIND),
                  key=lambda row: row["account_id"])
    if not rows:
        raise ValueError("No enabled Claude subscription account is registered; select a Claude account")
    return rows[0]["route_id"]


def profile(profile_id: str, *, allow_disabled: bool = False) -> dict[str, Any]:
    from management_portal.execution.accounts.registrations import registrations
    from management_portal.execution.accounts.hosting import account_home
    profile_id = profile_id or unqualified_route()
    row = next((row for row in registrations("claude") if profile_id in (row["route_id"], row["account_id"])), None)
    if not row:
        raise ValueError(f"Claude route is unavailable: {profile_id}")
    if row["kind"] == "subscription_login":
        entry = {"id": row["route_id"], "provider": "claude", "kind": NATIVE_KIND,
                 "enabled": row["enabled"], "config_dir": str(account_home("claude", row["account_id"])),
                 **row["config"]}
        # Registration accepts names and detailed model entries. Resolve both
        # into the catalog's representation without mutating the saved config.
        entry["models"] = [{"id": model} if isinstance(model, str) else model
                           for model in entry.get("models") or []]
    else:
        entry = {**AIProviderRegistry().get(row["config"]["api_id"]), "id": row["route_id"],
                 "api_id": row["config"]["api_id"], "account_id": row["account_id"]}
        entry["enabled"] = row["enabled"] and AIProviderRegistry.is_enabled(entry)
    if not supports_entry({**entry, "enabled": True}):
        raise ValueError(f"Unsupported Claude route: {profile_id}")
    if not allow_disabled and not AIProviderRegistry.is_enabled(entry):
        raise ValueError(f"Claude route is unavailable: {profile_id}")
    if is_native(entry):
        config_directory(entry)
        if any(entry.get(key) for key in ("api_key_file", "api_key_env", "base_url")):
            raise ValueError("Claude subscription routes cannot specify API credentials or an endpoint")
        model_catalog(entry)
    return entry


def config_directory(entry: dict[str, Any]) -> Path:
    raw = str(entry.get("config_dir") or "").strip()
    path = Path(raw)
    if not raw or not path.is_absolute() or path == Path("/") or ".." in path.parts:
        raise ValueError("Claude subscription route requires an absolute, account-specific config_dir")
    return path


def login_environment(entry: dict[str, Any]) -> dict[str, str]:
    """Select local Claude login without borrowing API/cloud credentials.

SDK subprocesses inherit the parent environment; explicit empty values mask
conflicting credentials. Login/refresh remains owned by the native CLI.
    """
    if not is_native(entry):
        raise ValueError("Expected a Claude subscription route")
    return {
        "CLAUDE_CONFIG_DIR": str(config_directory(entry)),
        "ANTHROPIC_BASE_URL": "https://api.anthropic.com",
        "ANTHROPIC_API_KEY": "",
        "ANTHROPIC_AUTH_TOKEN": "",
        "ANTHROPIC_PROFILE": "",
        "CLAUDE_CODE_OAUTH_TOKEN": "",
        "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": "",
        "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR": "",
        "CLAUDE_CODE_USE_BEDROCK": "",
        "CLAUDE_CODE_USE_VERTEX": "",
        "CLAUDE_CODE_USE_FOUNDRY": "",
        "ANTHROPIC_MODEL": "",
        "ANTHROPIC_SMALL_FAST_MODEL": "",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "",
    }


def _model_aliases(entry: dict[str, Any]) -> dict[str, str]:
    """Accept saved runtime aliases without offering ambiguous names in pickers."""
    rows = [row for row in entry.get("models") or []
            if isinstance(row, dict) and str(row.get("id") or "").strip() in AIProviderRegistry.models(entry)]
    ids = {str(row.get("id") or "").strip() for row in rows}
    aliases: dict[str, str] = {}
    for row in rows:
        values = row.get("aliases", [])
        if not isinstance(values, list):
            raise ValueError("Claude model aliases must be a list")
        for alias in values:
            if (not isinstance(alias, str) or not alias.strip() or alias != alias.strip()
                    or alias in ids or alias in aliases):
                raise ValueError("Claude model aliases must be unique and distinct from model IDs")
            aliases[alias] = str(row["id"]).strip()
    return aliases


def _supported_efforts(entry: dict[str, Any], row: dict[str, Any]) -> Any:
    if "support_efforts" in row or not is_declared(entry):
        return row.get("support_efforts", [] if is_native(entry) else list(EFFORTS))
    # A gateway's models offer the efforts their Model API declares, if any.
    declared = AIProviderRegistry.reasoning_efforts(entry, row, target="anthropic_messages")
    return [value for value in declared if value in EFFORTS]


def model_catalog(entry: dict[str, Any]) -> dict[str, Any]:
    enabled_models = set(AIProviderRegistry.models(entry))
    models: list[str] = []
    efforts: dict[str, list[str]] = {}
    rows = entry.get("models") or []
    if not rows and is_declared(entry):
        rows = [{"id": model} for model in AIProviderRegistry.harness_models(entry)]
        enabled_models = {row["id"] for row in rows}
    for row in rows:
        if not isinstance(row, dict) or not AIProviderRegistry.is_enabled(row):
            continue
        model = str(row.get("id") or "").strip()
        if model not in enabled_models or model in models:
            raise ValueError("Claude route requires unique, nonempty model IDs")
        supported = _supported_efforts(entry, row)
        if not isinstance(supported, list) or any(value not in EFFORTS for value in supported):
            raise ValueError(f"Invalid Claude effort capabilities for {model}")
        models.append(model)
        efforts[model] = list(dict.fromkeys(supported))
    default = str(entry.get("default_model") or "").strip()
    if not models or default not in models:
        raise ValueError("Claude route default_model must be an enabled model")
    _model_aliases(entry)
    return {
        "schema": "tfi.claude-runtime-catalog",
        "backend": "claude",
        "provider": "claude",
        "provider_profile": str(entry["id"]),
        "backend_route_id": str(entry["id"]),
        "label": str(entry.get("label") or entry["id"]),
        # A declared gateway is a service Portal has no probe for.
        "upstream_provider": "anthropic" if is_native(entry) else "model_api" if is_declared(entry) else "deepseek",
        "authentication": "claude_login" if is_native(entry) else "api_key",
        "source": "configured",
        "models": models,
        "default_model": default,
        "efforts_by_model": efforts,
        "service_tiers_by_model": {model: [] for model in models},
        "runtime_settings": ["model", "reasoning_effort", "permissions"],
        "settings_apply": "next_turn",
        # These are Portal adapter capabilities, not a claim about the CLI.
        "capabilities": {"turn": True, "fork": True, "release": True,
                         "active_turn_input": True, "compact": True,
                         "media": is_native(entry), "interactive_approvals": False},
    }


def catalog(profile_id: str) -> dict[str, Any]:
    # Existing sessions retain their capability display after registration is
    # disabled; execution still uses profile()'s enabled check.
    return model_catalog(profile(profile_id, allow_disabled=True))


def routes() -> list[dict[str, Any]]:
    from management_portal.execution.accounts.registrations import registrations
    result = []
    for value in registrations("claude"):
        if not value["enabled"]:
            continue
        try:
            result.append(catalog(str(value["route_id"])))
        except ValueError:  # a route whose Model API is gone or disabled hides only itself
            continue
    return result


def validate_settings(entry: dict[str, Any], model: str, effort: str = "") -> tuple[str, str]:
    data = model_catalog(entry)
    model = str(model or data["default_model"]).strip()
    model = _model_aliases(entry).get(model, model)
    effort = str(effort or "").strip()
    if model not in data["models"]:
        raise ValueError(f"Model {model!r} is not enabled for Claude route {entry['id']}")
    if effort and effort not in data["efforts_by_model"][model]:
        raise ValueError(f"Effort {effort!r} is not supported for Claude model {model!r}")
    return model, effort
