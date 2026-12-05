"""Operational RunScript binding and request construction."""
from pathlib import Path
import re
from typing import Any
from management_common.instance.manifest import load
from management_common.site.config import read_site_config


OPERATIONS = {
    "publish_release": "@admin",
    "install_provider_runtime": "@admin",
    "article_restore": "@admin",
    "colab_session": "@contributor",
}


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


def configured_device():
    return read_site_config().get("deployment", {}).get("google_cloud_devices", {}).get("compute_device_id")


def bound_operation(arguments):
    """Match the installed file itself and its authoritative execution Lineage."""
    path = arguments.get("path")
    if not isinstance(path, str) or not path.endswith(".py"):
        return None
    operation = Path(path).stem
    if operation not in OPERATIONS:
        return None
    try:
        if arguments.get("lineage_id") == lineage_id() and path == script_path(operation):
            return operation
    except ValueError:
        pass
    return None


def operation_requirement(operation, arguments):
    if operation != "colab_session":
        return OPERATIONS[operation], arguments["lineage_id"]
    inputs = arguments.get("arguments")
    if not isinstance(inputs, dict):
        return None
    device = inputs.get("resource_id")
    if not isinstance(device, str) or not re.fullmatch("device_[0-9a-f]{12}", device) or device != configured_device():
        return None
    return OPERATIONS["colab_session"], device


def standard_invocation(arguments):
    path = arguments["path"]
    return (arguments.get("runtime", "python") == "python" and not arguments.get("argv")
            and arguments.get("cwd", str(Path(path).parent)) == str(Path(path).parent)
            and not arguments.get("exclusive_key"))
