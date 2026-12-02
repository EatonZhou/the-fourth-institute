"""Reauthorize Web-owned WALL receipts and reload separately protected views."""
from .tools import DECLARATIONS


def view(inv, receipt):
    from . import backend
    from .tool_handlers import _inputs
    actor, args = _inputs(inv)
    if inv.name == "RegisterWallProject":
        backend._require_project_change(actor, args["project_id"])
        return {"project": backend.project(receipt["project"]["id"], actor)}
    if inv.name == "UnregisterWallProject":
        return receipt  # The successful operation has already removed the project.
    project = args["project"]
    record = backend.project(project, actor)
    if inv.name in ("CreateWallBlock", "UpdateWallBlock"):
        block = backend.block(project, receipt["block"]["id"], actor)["block"]
        return {**receipt, "block": block}
    if inv.name in ("MarkWallBlockRead", "SetWallBlockReviewed"):
        backend.block(project, args["block"], actor)
    elif inv.name == "UpdateWallAutomation":
        return {"automation": record["automation"], "schedules": record.get("schedules", {})}
    elif inv.name in ("StartWallSearch", "RefreshWallSearch"):
        from management_portal import permission_system
        from management_portal.resources import semantic_search_jobs as jobs
        search_id = receipt["search_id"]
        if not permission_system.allows_roles(actor, [("@viewer", search_id)]):
            raise PermissionError("没有读取该搜索的权限")
        job = jobs.search_by_id("wall", search_id)
        if not job or job.get("deleted") or job.get("project") != project:
            raise KeyError("semantic search not found")
        return jobs.public_search(job)
    elif inv.name == "ApplyWallAction" and args["action"] == "discuss":
        current = backend.block(project, args["block"], actor)["block"]
        return {**receipt, "title": current["title"]}
    elif inv.name == "ApplyWallAction" and receipt.get("job"):
        job = backend._read_state()["jobs"].get(receipt["job"]["id"])
        if job and job.get("project") == project and job.get("actor") == actor:
            return {**receipt, "job": job}
    return receipt


REPLAY_VIEWS = {item.name: view for item in DECLARATIONS if item.mutates}
