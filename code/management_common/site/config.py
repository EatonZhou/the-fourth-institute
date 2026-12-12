"""Deployment-owned, non-secret site settings, read afresh by each caller."""
from __future__ import annotations

import hashlib
from functools import lru_cache
from management_common.instance.manifest import InstanceManifest, current_instance

DEFAULT_SITE_NAME = "TFI Portal"


def _site_name(name: object) -> str:
    if not isinstance(name, str) or not name.strip() or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ValueError("site_name must be a nonempty string without control characters")
    return name.strip()


def read_site_config(*, instance: InstanceManifest | None = None) -> dict:
    """Read feature settings from the explicitly selected instance."""
    data = (instance or current_instance()).site_settings()
    if "site_name" in data:
        data["site_name"] = _site_name(data["site_name"])
    return data


def site_name(*, instance: InstanceManifest | None = None) -> str:
    return _site_name((instance or current_instance()).site_setting("site_name", DEFAULT_SITE_NAME))


def portal_project_ids() -> list[str]:
    """Projects that own Portal's own development, such as its test cases and WALL entry."""
    deployment = read_site_config().get("deployment", {})
    config = deployment.get("development_projection", {}) if isinstance(deployment, dict) else None
    projects = config.get("project_ids", []) if isinstance(config, dict) else None
    if not isinstance(projects, list) or any(not isinstance(p, str) or not p.strip() for p in projects):
        raise ValueError("deployment.development_projection.project_ids must be a list of nonempty strings")
    return list(projects)


def browser_storage_namespace(*, instance: InstanceManifest | None = None) -> str:
    """Stable instance identity survives moves, code upgrades and site renames."""
    return _storage_namespace((instance or current_instance()).instance_id)


@lru_cache(maxsize=4)
def _storage_namespace(identity: str) -> str:
    return hashlib.sha256(("installation:" + identity).encode("utf-8")).hexdigest()
