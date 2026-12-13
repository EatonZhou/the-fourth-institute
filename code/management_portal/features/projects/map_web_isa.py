"""Portal Web handlers of the research map tool capabilities (``tools.handlers``).

The declarations are in ``research_map_instructions.py``; the map itself in
``research_map_store.py``.  A direction's outputs come from the resource
index: the readable resources of the Project whose ``links.related`` name it.
"""
from __future__ import annotations

OWNER = "web"

from heapq import heappush, heapreplace
from typing import Any

from management_portal.hatg.contracts import InstructionError, invalid, not_found
from management_portal.hatg.declarations import cursor_offset, offset_cursor
from management_portal.hatg.kernel import Invocation

PROJECTION = "research-map"
OUTPUTS_PER_DIRECTION = 30


def _store():
    from management_portal.features.projects import map_store as research_map_store

    return research_map_store


def _project(project_id: str, actor: str) -> dict[str, Any]:
    from management_portal.resources import get_resource_service

    # The map names one Project. Use the same authorized registry read as GetProject.
    try:
        item = get_resource_service().get(project_id, actor=actor)
    except (KeyError, FileNotFoundError, PermissionError):
        raise not_found(f"Project 不存在：{project_id}") from None
    if item.get("resource_type") != "project" or item.get("resource_id") != project_id:
        raise not_found(f"Project 不存在：{project_id}")
    return item


def _outputs(project_id: str, direction_ids: set[str], actor: str) -> dict[str, list[dict[str, Any]]]:
    from management_portal.resources import get_resource_service

    if not direction_ids:
        return {}
    # Keep the oldest retained item first. Earlier discovery wins ties
    # across pages, just as in a stable descending sort by modification time.
    outputs: dict[str, list[tuple[str, int, dict[str, Any]]]] = {}
    service = get_resource_service()
    offset = 0
    while True:
        page = service.query(actor=actor, projects=[project_id], include_attributes=True, limit=5000, offset=offset)
        start = offset
        for item in page.get("resources") or []:
            if not isinstance(item, dict):
                continue
            offset += 1
            attributes = item.get("attributes") or {}
            for relation in attributes.get("relations") or []:
                if not isinstance(relation, dict):
                    continue
                target = relation.get("target_id")
                if relation.get("kind") != "related" or target not in direction_ids:
                    continue
                recent = outputs.setdefault(target, [])
                moment = str((item.get("source") or {}).get("modified_at") or "")
                full = len(recent) == OUTPUTS_PER_DIRECTION
                if full and moment <= recent[0][0]:
                    continue
                author = (attributes.get("version") or {}).get("updated_by") or {}
                entry = {
                    "resource_id": str(item.get("resource_id") or ""), "resource_type": str(item.get("resource_type") or ""),
                    "title": str(item.get("title") or ""), "url": str(item.get("url") or ""),
                    "modified_at": moment,
                    "modified_by": (author.get("agent") or author.get("user") or "") if isinstance(author, dict) else str(author),
                }
                (heapreplace if full else heappush)(recent, (moment, -offset, entry))
        if offset == start or offset >= int(page.get("total") or 0):
            break
    return {direction_id: [entry for _, _, entry in sorted(items, reverse=True)]
            for direction_id, items in outputs.items()}


def _changed(project_id: str, actor: str, fields: list[str]) -> None:
    from management_portal.notifications import publish_projection_change

    publish_projection_change(PROJECTION, project_id, actor=actor, fields=fields)


def get_research_map(inv: Invocation) -> dict[str, Any]:
    project_id = inv.argument("project_id")
    project = _project(project_id, inv.caller)
    revision = inv.argument("revision")
    try:
        result = _store().read(project_id, revision=revision, goal=str(project.get("summary") or ""))
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    # Outputs are what the index holds now, so a past revision shows none.
    wanted = revision is None and inv.argument("include_outputs") is not False
    ids = {item["direction_id"] for item in result["directions"]}
    result["outputs"] = _outputs(project_id, ids, inv.caller) if wanted else {}
    return result


def apply_research_map_changes(inv: Invocation) -> dict[str, Any]:
    from management_common.principal.principal_core import actor_principal

    project_id = inv.argument("project_id")
    project = _project(project_id, inv.caller)
    changes = inv.argument("changes") or []
    teams = {team for change in changes if isinstance(change, dict)
             for team in (change.get("teams") or (change.get("fields") or {}).get("teams") or [])
             if isinstance(team, str)}
    if teams:
        from management_portal.society_service import get_society_service

        team = get_society_service().project.project_teams([project_id], inv.caller)[project_id]
        known = {team["project_lineage_id"], *(item["lineage_id"] for item in team["lineages"])} - {""}
        unknown = sorted(teams - known)
        if unknown:
            raise invalid("teams 只能是这个项目中你能读到的 Lineage：" + "、".join(unknown))
    store = _store()
    try:
        result = store.apply(project_id, inv.argument("expected_revision"), changes, actor=inv.caller,
                             resident=actor_principal(inv.caller).kind == "resident",
                             goal=str(project.get("summary") or ""))
    except store.MapConflict as exc:
        raise InstructionError("instruction.version_conflict", str(exc),
                               details={"project_id": project_id, "current_revision": exc.current}) from exc
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    _changed(project_id, inv.caller, ["map"])
    from management_portal.features.projects import map_automation as research_map_automation

    research_map_automation.ensure(project_id, inv.caller)
    return result


def list_research_map_changes(inv: Invocation) -> dict[str, Any]:
    project_id = inv.argument("project_id")
    _project(project_id, inv.caller)
    limit = inv.argument("limit") or 100
    after = cursor_offset(inv.argument("cursor"))
    changes = _store().history(project_id, after=after, limit=limit + 1)
    page = {"changes": changes[:limit]}
    # Output links are current index facts, not a historical map snapshot.
    # Supply them once, alongside the first page, with their own time/author.
    if not after:
        current = _store().read(project_id)
        page["output_changes"] = _outputs(project_id, {item["direction_id"] for item in current["directions"]}, inv.caller)
    if len(changes) > limit:
        page["next_cursor"] = offset_cursor(changes[limit - 1]["revision"])
    return page




def update_research_map_layout(inv: Invocation) -> dict[str, Any]:
    project_id = inv.argument("project_id")
    _project(project_id, inv.caller)
    try:
        result = _store().update_layout(project_id, inv.argument("positions"), actor=inv.caller)
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    _changed(project_id, inv.caller, ["layout"])
    return {"layout": result["layout"], "layout_revision": result["layout_revision"]}


HANDLERS = {
    "GetResearchMap": get_research_map,
    "ApplyResearchMapChanges": apply_research_map_changes,
    "ListResearchMapChanges": list_research_map_changes,
    "UpdateResearchMapLayout": update_research_map_layout,
}
