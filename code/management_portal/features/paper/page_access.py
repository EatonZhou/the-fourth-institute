"""Paper write targets shared by the HTTP and Tool entry points."""
import re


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
