"""Operations ResourceService delegates to other Portal owners."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ResourceServicePorts:
    execution_status: Callable[..., dict[str, Any]]
    execution_owner_state: Callable[[str], dict[str, Any]]
    relocate_provider_sessions: Callable[[Path, Path], dict[str, Any]]
    resolve_application_lineage: Callable[..., str]
    resource_index: Callable[[], Any]
    readonly_index_snapshot: Callable[[], Mapping[str, Any]]
    install_feature_storage: Callable[[], None]
    install_index_storage: Callable[[], None]
    install_workbench_storage: Callable[[], None]
    release_resident: Callable[..., None]
    install_workbench_resolver: Callable[[Any], None]
    install_workbench_mutation_provider: Callable[[Any], None]


_ports: ResourceServicePorts | None = None


def bind_resource_service_ports(ports: ResourceServicePorts) -> None:
    global _ports
    _ports = ports


def service_ports() -> ResourceServicePorts:
    if _ports is None:
        raise RuntimeError("Resource service ports are not configured")
    return _ports
