"""Paper write targets shared by the HTTP and Tool entry points."""
import re


def require_resource(resource_id, actor):
    from management_portal.web import web_resources
    return web_resources._require_resource(resource_id, actor)


def require_update(actor, *identifiers):
    from management_portal import permission_system

    targets = set(identifiers)
    if not actor or not targets or not all(targets) or not targets.issubset(
            permission_system.permitted_ids(actor, "UpdateResource", "resource_id", sorted(targets))):
        raise PermissionError("Contributor permission required")


def require_record_update(payload, record, actor):
    paper_id = str(record.get("paper_id") or "").strip()
    require_update(actor, paper_id)
    requested = str(payload.get("paper_id") or "").strip()
    if requested and requested != paper_id:
        raise ValueError("Record belongs to another paper")


def readable_ids(actor, identifiers):
    from management_portal import permission_system

    return permission_system.permitted_ids(actor, "ReadResource", "address", identifiers)


def require_read(actor, paper_id):
    if not actor or not paper_id or paper_id not in readable_ids(actor, [paper_id]):
        raise PermissionError("Paper viewer required")


def readable_papers(actor, papers):
    visible = readable_ids(actor, [p["id"] for p in papers])
    return [p for p in papers if p["id"] in visible]


def payload_project_ids(payload: dict) -> list[str]:
    values: list[object] = []
    raw_project_ids = payload.get("project_ids")
    if isinstance(raw_project_ids, list):
        values.extend(raw_project_ids)
    elif isinstance(raw_project_ids, str):
        values.extend(re.split(r"[,;\n]", raw_project_ids))
    values.extend(
        payload.get(key)
        for key in ("project", "project_id", "session")
        if payload.get(key) not in (None, "")
    )
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        project_id = str(value or "").strip()
        key = project_id.casefold()
        if not project_id or key in seen:
            continue
        seen.add(key)
        result.append(project_id)
    return result


def authorize_write(data, actor, *, registration, project_ids, require_resource, require_active_actor):
    projects = project_ids(data)
    if registration and projects:
        data["project_ids"] = projects
        if not str(data.get("session") or "").strip():
            data["session"] = projects[0]
    paper_id = str(data.get("paper_id") or "").strip()
    if paper_id.startswith("paper_"):
        require_resource(paper_id, actor)
    elif projects:
        require_active_actor(actor)
