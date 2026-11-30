"""Paper material-reference resolution for Resident input."""


def resolve_message_context_references(inv):
    from .chat_research import resolve_reference
    args = inv.call.arguments
    if args['reference'].get('type') == 'business.history':
        from .business_history import resolve
        return {'snapshot': resolve(actor=inv.caller, target_resident_id=args['target_resident_id'], reference=args['reference'])}
    if args['reference'].get('type') == 'paper.task-material':
        from .agent_materials import resolve_task_reference
        return {'snapshot': resolve_task_reference(actor=inv.caller, target_resident_id=args['target_resident_id'], reference=args['reference'])}
    return {'snapshot': resolve_reference(actor=inv.caller,
        target_resident_id=args['target_resident_id'], reference=args['reference'])}

HANDLERS = {"ResolveMessageContextReferences": resolve_message_context_references}


def register_paper(inv):
    from .registration import register_paper as register
    from management_portal.web import web_resources

    payload = inv.arguments
    projects = payload.get("project_ids") or []
    for project in projects:
        web_resources._require_resource(project, inv.caller)
    if projects:
        payload["session"] = projects[0]
    result = register(payload, inv.caller, operation_id="RegisterPaper:" + (inv.idempotency_key or inv.instruction_id))
    paper_id = result["paper"]["id"]
    web_resources._notify_resource_index(resource_id=paper_id, resource_type="paper", kind="created")
    return {"paper_id": paper_id}


def archive_operation(inv):
    from . import favorites
    args = inv.arguments
    actor = inv.caller
    owner = args.get("owner")
    if inv.name == "SetResidentPaperArchiveCollaboration":
        return favorites.set_resident_collaboration(actor, args["enabled"])
    if inv.name == "ListPaperArchives":
        return {"archives": favorites.archives(actor, args.get("paper_id", ""), owner=owner)}
    if inv.name == "CreatePaperArchive":
        return favorites.create_archive(actor, args["archive"], owner=owner)
    if inv.name == "GetPaperArchiveTree":
        return favorites.archive_tree(actor, args["archive"], owner=owner)
    if inv.name == "CreatePaperArchiveFolder":
        return favorites.create_folder(actor, args["archive"], args.get("parent_id", ""), args["name"], owner=owner)
    if inv.name == "PlacePaperInArchive":
        return favorites.place_paper(actor, args["archive"], args["paper_id"], args.get("folder_id", ""), owner=owner)
    return favorites.set_favorite(actor, args["paper_id"], args["favorite"], args.get("archive", ""), owner=owner)


HANDLERS["RegisterPaper"] = register_paper
for name in ("SetResidentPaperArchiveCollaboration", "ListPaperArchives", "CreatePaperArchive", "GetPaperArchiveTree",
             "CreatePaperArchiveFolder", "PlacePaperInArchive", "SetPaperFavorite"):
    HANDLERS[name] = archive_operation
