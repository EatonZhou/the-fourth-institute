"""Initial Society selections for the two tool surfaces granted by Plan 4749."""
NOTICE = "builtin:notice_board"
RESEARCH = "builtin:research_map"
CAPABILITIES = {
    NOTICE: ("CreatePost", "CreateReply", "DeletePost", "DeleteReply", "GetPost", "ListPosts",
             "SetPostUnread", "UpdatePost", "UpdatePostMarks", "UpdatePostReadVersion"),
    RESEARCH: ("ApplyResearchMapChanges", "GetResearchMap", "ListResearchMapChanges", "UpdateResearchMapLayout"),
}


def installed_defaults():
    from management_portal.tools.tool_contracts import tool_declarations

    installed = {}
    for declaration in tool_declarations().values():
        key = "builtin:" + declaration.tool
        if key in CAPABILITIES:
            installed.setdefault(key, set()).add(declaration.name)
    for key, names in installed.items():
        missing = set(CAPABILITIES[key]) - names
        if missing:
            raise ValueError(f"Missing default Tool capabilities for {key}: {sorted(missing)}")
    return installed.keys()


def append_defaults(settings, *, installed, project_lineage, resolve):
    config = settings.get("capability_config", {})
    tools = config.get("tools", [])
    refs = {item["ref"] for item in tools}
    additions = []
    for key in ((NOTICE, RESEARCH) if project_lineage else (NOTICE,)):
        if key not in installed:
            continue
        ref = resolve(key)
        if ref not in refs:
            additions.append({"ref": ref, "enabled": True, "required": False,
                              "capabilities": list(CAPABILITIES[key])})
    if not additions:
        return settings
    return {**settings, "capability_config": {**config, "tools": [*tools, *additions]}}


def initial_settings(connection, record):
    from management_portal.resources.tool_store import get_tool_by_key

    settings = record["execution_settings"]
    if record.get("source_resident_id"):
        return settings  # Fork initialization has already staged the source settings.
    project = connection.execute("SELECT 1 FROM lineages WHERE lineage_id=%s AND is_project_entry",
                                 (record["lineage_id"],)).fetchone()
    return append_defaults(settings, installed=installed_defaults(), project_lineage=bool(project),
                           resolve=lambda key: get_tool_by_key(key)["resource_id"])
