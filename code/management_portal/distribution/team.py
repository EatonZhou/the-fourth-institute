"""The Residents that carry out a release run, taken from the site settings."""
from __future__ import annotations

from management_common.site.config import read_site_config

_KEYS = {
    "facade": "facade_resident_id",
    "responsible": "responsible_resident_id",
    "supervisor": "supervisor_resident_id",
}


def release_team() -> dict[str, str]:
    """Return facade, responsible and supervisor Resident IDs of `deployment.distribution`.

    A site that has not named them cannot start release runs; the error says which setting is missing.
    """
    settings = read_site_config().get("deployment", {}).get("distribution", {})
    team = {role: str(settings.get(key, "")).strip() for role, key in _KEYS.items()}
    missing = [f"deployment.distribution.{_KEYS[role]}" for role, value in team.items() if not value]
    if missing:
        raise ValueError("尚未配置发行团队，请在站点设置中填写：" + "、".join(missing))
    return team
