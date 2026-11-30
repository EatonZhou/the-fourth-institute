"""Classification a test gets when neither it nor its file declares one (see catalog_source)."""
from __future__ import annotations

from management_common.architecture_paths import test_module_patterns


def module_for(path: str) -> str:
    # Layout directories describe where tests live, not the behavior they verify.
    value = path.rsplit("/", 1)[-1].casefold()
    for token, module in test_module_patterns():
        if token in value:
            return module
    return "platform.core"


def importance_for(path: str, title: str) -> str:
    value = f"{path} {title}".casefold()
    if "test_lab" in value or "test_local_development" in value:
        return "P0"
    if any(token in value for token in ("access_control", "identity_bootstrap", "security", "release", "runtime_status")):
        return "P1"
    if any(token in value for token in ("benchmark", "experiment", "soak", "visual")):
        return "P3"
    return "P2"


def aspects_for(path: str) -> list[str]:
    value = path.casefold()
    result = ["functional"]
    if "performance" in value or "benchmark" in value:
        result.append("performance")
    if "architecture" in value or "_boundaries" in value:
        result.append("architecture-conformance")
    return result
