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


HANDLERS["RegisterPaper"] = register_paper
