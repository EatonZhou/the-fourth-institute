"""Service template, process defaults and account runtime path shared by Kimi clients."""
import sys
import tomllib
from pathlib import Path

from management_common.code_environment import provider_entry
from management_common.portal.paths import path as portal_path
from management_common.provider.account_paths import runtime_root
from management_common.site.config import read_site_config


def root():
    return runtime_root() / "kimi"


def settings() -> dict:
    return read_site_config().get('deployment', {}).get('kimi', {})


DEFAULT_BINARY = provider_entry("kimi_runtime_current") / (
        "kimi.cmd" if sys.platform == "win32" else "bin/kimi")
DEFAULT_HOME = portal_path("provider-state") / "kimi-code"
DEFAULT_CONFIG_TEMPLATE = (Path(__file__).resolve().parents[3] / 'systemd/portal-kimi-code-config.toml')


def model_catalog() -> dict:
    template = DEFAULT_CONFIG_TEMPLATE
    text = template.read_text(encoding="utf-8")
    for placeholder in ("__PORTAL_KIMI_DEFAULT_MODEL__", "__PORTAL_KIMI_BASE_URL__", "__PORTAL_KIMI_API_KEY__"):
        text = text.replace(placeholder, '""')
    entries = tomllib.loads(text).get("models") or {}
    models = list(entries)
    if not models:
        raise ValueError("Kimi Code config template has no models")
    default = str(settings().get("default_model", "")).strip() or models[0]
    if default not in models:
        raise ValueError("Kimi Code default model is not in the config template")
    return {"models": models, "default_model": default, "efforts_by_model": {}, "service_tiers_by_model": {},
            "context_windows": {model: int(entry.get("max_context_size") or 0) for model, entry in entries.items()}}


DEFAULT_MODEL = model_catalog()["default_model"]
