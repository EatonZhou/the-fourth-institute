"""WALL owner adapters. Actor comes exclusively from the authenticated invocation."""
import json

from management_common.principal.principal_core import actor_principal
from management_portal.web import page_api_auth

from .replay_views import view as replay_view
from .tools import DECLARATIONS

OWNER = "web"


def _inputs(inv):
    principal = actor_principal(inv.caller)
    auth = {"type": {"user": "user", "resident": "agent"}.get(principal.kind), "id": principal.id,
            "lineage_id": inv.argument("lineage_id")}
    actor = page_api_auth.authorize(auth)
    data = {key: value for key, value in inv.arguments.items() if key != "lineage_id"}
    if inv.declaration.mutates and len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()) > 262144:
        raise ValueError("WALL 请求超过大小限制")
    return actor, data


def projects(inv):
    from . import backend
    actor, _ = _inputs(inv)
    return backend.projects(actor)


def board(inv):
    from . import backend
    actor, args = _inputs(inv)
    return {"board": backend.board(args["project"], actor, args.get("refresh", False), args.get("signature", ""))}


def block(inv):
    from . import backend
    actor, args = _inputs(inv)
    return backend.block(args["project"], args["block"], actor)


def source(inv):
    from . import backend
    actor, args = _inputs(inv)
    return backend.source_document(args["project"], args["source"], actor)


def case_binding(inv):
    from . import backend
    actor, args = _inputs(inv)
    return backend.test_binding({"case_id": [args["case_id"]]}, actor)


def owner_operation(name):
    def invoke(inv):
        from . import backend
        actor, args = _inputs(inv)
        return getattr(backend, name)(args, actor)
    return invoke


def searches(inv):
    from management_portal.resources import semantic_search_jobs as jobs
    actor, args = _inputs(inv)
    if inv.name == "ListWallSearches":
        from management_portal import permission_system
        from . import backend
        project = args["project"]
        backend.project(project, actor)
        records = [row for row in jobs.surface("wall").store.load()
                   if row.get("surface") == "wall" and row.get("project") == project and not row.get("deleted")]
        records.sort(key=lambda row: int(row.get("updated_at") or row.get("created_at") or 0), reverse=True)
        visible = []
        for row in records:
            search_id = row["search_id"]
            if permission_system.allows_roles(actor, [("@viewer", search_id)]):
                visible.append(jobs.get_search("wall", search_id, actor))
                if len(visible) == 80:
                    break
        return {"searches": visible}
    action = {"StartWallSearch": jobs.start_search, "RefreshWallSearch": jobs.refresh_search,
              "DeleteWallSearch": jobs.delete_search}[inv.name]
    return action("wall", args, actor)


def replay(inv, receipt):
    actor, args = _inputs(inv)
    return replay_view(inv.name, receipt, actor, args)


REPLAY_VIEWS = {item.name: replay for item in DECLARATIONS if item.mutates}

HANDLERS = {
    "ListWallProjects": projects, "GetWallBoard": board, "GetWallBlock": block, "GetWallSource": source,
    "GetWallTestBinding": case_binding,
    "PreviewWallDocumentation": owner_operation("documentation_preview"),
    "UnregisterWallProject": owner_operation("unregister"),
    "RegisterWallProject": owner_operation("register"), "CreateWallBlock": owner_operation("create"),
    "UpdateWallBlock": owner_operation("edit"), "ApplyWallAction": owner_operation("action"),
    "UpdateWallAutomation": owner_operation("automation"), "MarkWallBlockRead": owner_operation("mark_read"),
    "SetWallBlockReviewed": owner_operation("set_reviewed"), "ListWallSearches": searches,
    "StartWallSearch": searches, "RefreshWallSearch": searches, "DeleteWallSearch": searches,
}
