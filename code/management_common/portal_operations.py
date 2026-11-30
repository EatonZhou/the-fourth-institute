"""Operational RunScript binding and request construction."""
from pathlib import Path
import re
from typing import Any
from management_common.instance.manifest import load
from management_common.site.config import read_site_config


OPERATIONS = frozenset({"publish_release", "install_provider_runtime", "colab_session", "article_restore"})


LINEAGE_ID = re.compile(r"lineage_[0-9a-f]{12}")


def lineage_id() -> str:
    deployment = read_site_config().get("deployment", {})
    config = deployment.get("portal_operations", {}) if isinstance(deployment, dict) else {}
    identifier = config.get("lineage_id") if isinstance(config, dict) else None
    if not isinstance(identifier, str) or not LINEAGE_ID.fullmatch(identifier):
        raise ValueError("deployment.portal_operations.lineage_id 须配置固定的 Portal 运维 Lineage ID")
    return identifier


def script_path(operation: str) -> str:
    if operation not in OPERATIONS:
        raise ValueError("Unknown Portal operation")
    root = load().code_root().resolve()
    path = root / "scripts" / f"{operation}.py"
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Portal 运维脚本未安装：{operation}")
    return str(path)


def run_arguments(operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "lineage_id": lineage_id(), "path": script_path(operation), "runtime": "python",
        "arguments": arguments,
    }
