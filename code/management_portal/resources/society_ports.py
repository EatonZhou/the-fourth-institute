"""Society operations required by ResourceService."""
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any


Record = Mapping[str, Any]


@dataclass(frozen=True)
class SocietyResourcePorts:
    file_reaches: Callable[..., bool]
    workspace_reaches: Callable[..., bool]
    hidden_private_ids: Callable[[object, Iterable[Record]], set[str]]
    is_personal_lineage: Callable[[Record], bool]
    lineage_folder: Callable[[str], Path]
    parse_program_resource_suffix: Callable[[str], tuple[str, str]]
    lineage_program_projection: Callable[[str, str], dict[str, Any]]
    resident_projection: Callable[[str], dict[str, Any]]
    lineage_projection: Callable[[str], dict[str, Any]]
    family_projection: Callable[[str], dict[str, Any]]
    unregister_workspace: Callable[..., Any]
    project_resources: Callable[[Iterable[Record]], list]
    projection_transaction: Callable[..., AbstractContextManager]
    live_projection: Callable[..., Any]
    live_resident_workspaces: Callable[[], Mapping[str, str]]
    readonly_resident_workspaces: Callable[[], Mapping[str, str]]
    provision_project_principal: Callable[[str, str], dict[str, Any]]
    get_resident: Callable[[str, str], dict[str, Any]]
    project_teams: Callable[[list[str], str], dict[str, Any]]
    delete_project: Callable[[str, str], dict[str, Any]]
    rename_project: Callable[..., dict[str, Any]]
    describe_lineage_change_permissions: Callable[..., dict[str, Any]]
    migrate_tool_selections: Callable[..., int]


_ports: SocietyResourcePorts | None = None


def bind_society_resource_ports(ports: SocietyResourcePorts) -> None:
    global _ports
    _ports = ports


def society() -> SocietyResourcePorts:
    if _ports is None:
        raise RuntimeError("Resource Society ports are not configured")
    return _ports
