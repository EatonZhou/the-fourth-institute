"""Portal Web handlers of the research map tool capabilities (``tools.handlers``).

The declarations are in ``map_instructions.py``; the map itself in
``map_store.py``.  A direction's outputs come from the resource
index: the readable resources of the Project whose ``links.related`` name it.
"""
from __future__ import annotations

OWNER = "web"

from datetime import datetime, timezone
from heapq import heappush, heapreplace
from typing import Any

from management_portal.hatg.contracts import InstructionError, invalid, not_found
from management_portal.hatg.declarations import cursor_offset, offset_cursor
from management_portal.hatg.kernel import Invocation

from .map_history import instant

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


def _resource_page(project_id, actor, offset, limit):
    from management_portal.resources import get_resource_service

    page = get_resource_service().query(actor=actor, projects=[project_id], include_attributes=True,
                                        limit=limit, offset=offset)
    rows, total = page["resources"], page["total"]
    end = offset + len(rows)
    if (page.get("offset", offset) != offset or len(rows) > limit or end > total
            or (not rows and offset < total)):
        raise InstructionError("instruction.version_conflict", "研究地图产出分页不完整，请重新读取")
    return rows, total, page.get("index_updated_at", "")


def _related(rows, direction_ids):
    for row in rows:
        attributes = row.get("attributes") or {}
        targets = {link["target_id"] for link in attributes.get("relations") or []
                   if isinstance(link, dict) and link.get("kind") == "related"
                   and link.get("target_id") in direction_ids}
        if targets:
            yield row, targets, str((row.get("source") or {}).get("modified_at") or "")


def _entry(row, modified_at):
    author = ((row.get("attributes") or {}).get("version") or {}).get("updated_by") or {}
    return {"resource_id": row["resource_id"], "resource_type": str(row.get("resource_type") or ""),
            "title": str(row.get("title") or ""), "url": str(row.get("url") or ""),
            "modified_at": modified_at,
            "modified_by": (author.get("agent") or author.get("user") or "") if isinstance(author, dict) else str(author)}


def _outputs(project_id: str, direction_ids: set[str], actor: str) -> dict[str, Any]:
    """Count all readable links, retaining only the newest details per direction."""
    counts = dict.fromkeys(direction_ids, 0)
    heaps = {}
    offset = order = 0
    snapshot = None
    while direction_ids:
        rows, total, stamp = _resource_page(project_id, actor, offset, 5000)
        if snapshot is not None and snapshot != (total, stamp):
            raise InstructionError("instruction.version_conflict", "读取产出时资源索引已变化，请重新读取")
        snapshot = total, stamp
        for row, targets, modified_at in _related(rows, direction_ids):
            order += 1
            # Ties preserve the resource query's stable order across page boundaries.
            key = (instant(modified_at) if modified_at else datetime.min.replace(tzinfo=timezone.utc), -order)
            entry = None
            for target in targets:
                counts[target] += 1
                recent = heaps.setdefault(target, [])
                full = len(recent) == OUTPUTS_PER_DIRECTION
                if full and key <= recent[0][0]:
                    continue
                if entry is None:
                    entry = _entry(row, modified_at)
                (heapreplace if full else heappush)(recent, (key, entry))
        offset += len(rows)
        if offset == total:
            break
    return {"output_counts": counts,
            "outputs": {target: [entry for _, entry in sorted(items, reverse=True)]
                        for target, items in heaps.items()}}


def _output_changes(project_id, actor, after, limit, since, until):
    if not since or not until:
        raise invalid("产出时间窗需要 since 和 until")
    try:
        start, stop = instant(since), instant(until)
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    if start > stop:
        raise invalid("since 不能晚于 until")
    revision, ids = _store().output_scope(project_id)
    rows, total, stamp = _resource_page(project_id, actor, after, limit) if ids else ([], 0, "")
    # The cursor counts authorized resources, including non-matches. An empty
    # window page can still have a successor. Emit a multi-direction hit once.
    changes = [{**_entry(row, at), "direction_ids": sorted(targets)}
               for row, targets, at in _related(rows, ids) if at and start < instant(at) <= stop]
    end = after + len(rows)
    return {"revision": revision, "output_changes": changes, "scanned": len(rows),
            "total": total, "index_updated_at": stamp,
            "next_cursor": offset_cursor(end) if end < total else ""}


def _changed(project_id: str, actor: str, fields: list[str]) -> None:
    from management_portal.notifications import publish_projection_change

    publish_projection_change(PROJECTION, project_id, actor=actor, fields=fields)


def get_research_map(inv: Invocation) -> dict[str, Any]:
    project_id = inv.argument("project_id")
    project = _project(project_id, inv.caller)
    revision = inv.argument("revision")
    if inv.argument("view") == "outputs":
        if revision is not None or inv.argument("include_outputs") is False:
            raise invalid("产出视图只支持当前地图，不能指定 revision 或关闭 include_outputs")
        current, ids = _store().output_scope(project_id)
        return {"project_id": project_id, "revision": current, **_outputs(project_id, ids, inv.caller)}
    try:
        result = _store().read(project_id, revision=revision, goal=str(project.get("summary") or ""))
    except LookupError as exc:
        raise not_found(str(exc)) from exc
    # Outputs are what the index holds now, so a past revision shows none.
    wanted = revision is None and inv.argument("include_outputs") is not False
    ids = {item["direction_id"] for item in result["directions"]}
    result.update(_outputs(project_id, ids, inv.caller) if wanted else {"outputs": {}, "output_counts": {}})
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
    since, until = inv.argument("since"), inv.argument("until")
    through = inv.argument("through_revision")
    if inv.argument("view") == "outputs":
        if through is not None:
            raise invalid("产出视图不能指定 through_revision")
        return _output_changes(project_id, inv.caller, after, limit, since, until)
    if since is not None or until is not None:
        raise invalid("since 和 until 只用于产出视图")
    if limit > 500:
        raise invalid("每页最多读取 500 条修订")
    changes = _store().history(project_id, after=after, limit=limit + 1, through=through)
    page = {"changes": changes[:limit]}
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
