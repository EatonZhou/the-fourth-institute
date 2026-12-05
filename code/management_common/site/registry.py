from __future__ import annotations

from copy import deepcopy

from management_common.portal.paths import path as portal_path
from management_common.portal.network import DEFAULT_PORT, router_port


PORTAL_PORT = DEFAULT_PORT

SHARED_PATHS = {area: str(portal_path(area)) for area in ('projects', 'lineages', 'skills', 'papers', 'uploads', 'features', 'provider-state')}


MODULES = [
    {
        "id": "knowledge",
        "title": "Knowledge",
        "route": "/knowledge",
        "entry_port": PORTAL_PORT,
        "entry_path": "/knowledge/",
        "requires_auth": False,
        "write_capabilities": [],
        "handler_kind": "mounted-board",
        "summary_label": "Knowledge board",
    },
    {
        "id": "projects",
        "title": "Project",
        "route": "/projects",
        "entry_port": PORTAL_PORT,
        "entry_path": "/projects/",
        "requires_auth": False,
        "write_capabilities": ["create-project", "update-status", "update-ddl", "update-project-type"],
        "handler_kind": "mounted-board",
        "summary_label": "Project board",
    },
    {
        "id": "skills",
        "title": "Skills",
        "route": "/skills",
        "entry_port": PORTAL_PORT,
        "entry_path": "/skills/",
        "requires_auth": False,
        "write_capabilities": ["edit-skill"],
        "handler_kind": "mounted-board",
        "summary_label": "Skills board",
    },
    {
        "id": "lineage",
        "title": "Lineage",
        "route": "/lineage",
        "entry_port": PORTAL_PORT,
        "entry_path": "/lineage",
        "requires_auth": False,
        "write_capabilities": ["agent-chat", "agent-control"],
        "handler_kind": "portal-page",
        "summary_label": "Lineage workbench",
    },
    {
        "id": "explore",
        "title": "Explore",
        "route": "/explore",
        "entry_port": PORTAL_PORT,
        "entry_path": "/explore",
        "requires_auth": False,
        "write_capabilities": ["experiment-create", "experiment-run", "agent-control"],
        "handler_kind": "portal-page",
        "summary_label": "Experiment exploration tree",
    },
    {
        "id": "paper",
        "title": "Paper",
        "route": "/paper",
        "entry_port": PORTAL_PORT,
        "entry_path": "/paper",
        "requires_auth": False,
        "write_capabilities": ["paper-register", "paper-review", "paper-chat"],
        "handler_kind": "portal-page",
        "summary_label": "Paper research workspace",
    },
    {
        "id": "test",
        "title": "Test",
        "route": "/test",
        "entry_port": PORTAL_PORT,
        "entry_path": "/test",
        "requires_auth": False,
        "write_capabilities": ["test-run", "test-catalog", "test-analysis"],
        "handler_kind": "portal-page",
        "summary_label": "Portal test observatory",
    },
]


def get_module_registry() -> list[dict]:
    modules = deepcopy(MODULES)
    port = router_port()
    for module in modules:
        module["entry_port"] = port
    return modules


def get_runtime_config() -> dict:
    modules = get_module_registry()
    return {
        "portal": {
            "title": "TFI Portal",
            "port": router_port(),
        },
        "paths": deepcopy(SHARED_PATHS),
        "modules": modules,
        "routes": {
            module["id"]: module["route"]
            for module in modules
        },
    }
