"""Knowledge projections and archive operations for the signed-in native page."""
from knowledge_board_lan import knowledge_backend
from management_portal.hatg.contracts import InstructionError
from management_portal.hatg.declarations import page_arguments, offset_cursor
from management_portal.resources import get_resource_service, knowledge_archive_backend, resource_views, semantic_search_jobs
from . import knowledge_item_chat_backend, web_resources


def index(inv):
    args = page_arguments(inv.arguments)
    result = resource_views.knowledge_index(
        active_only=inv.argument("active_only", True), semantic_search_id=inv.argument("semantic", ""),
        offset=args.get("offset", 0), limit=inv.argument("limit"), refresh=inv.argument("refresh", False),
        wait_seconds=inv.argument("wait", 0), excluded_resource_types=("skill", "experiment") if inv.argument("exclude_specialized") else (),
        actor=inv.caller, service=get_resource_service())
    page = result["page"]
    if page["has_more"]:
        return {**result, "next_cursor": offset_cursor(page["next_offset"])}
    return result


def item(inv):
    kb_id = inv.argument("kb_id")
    service = get_resource_service()
    if service.validate_id(kb_id).resource_type == "article":
        web_resources._require_resource(kb_id, inv.caller)
        return knowledge_backend.public_item_record(knowledge_backend.resolve_item_record(kb_id, active_only=False))
    return resource_views.knowledge_item(kb_id, service=service, actor=inv.caller)


def graph(inv):
    kb_id = inv.argument("kb_id")
    if kb_id:
        web_resources._require_resource(kb_id, inv.caller)
        data = knowledge_backend.build_item_graph(kb_id, actor=inv.caller)
    else:
        data = knowledge_backend.build_knowledge_graph(refresh=inv.argument("refresh", False), actor=inv.caller)
    return web_resources._filter_resource_graph(data, inv.caller)


def save_detail(inv):
    web_resources._require_resource(inv.argument("kb_id").partition("/")[0], inv.caller)
    try:
        return knowledge_backend.save_detail(inv.arguments, inv.caller, service=get_resource_service(), notify_index=web_resources._notify_resource_index)
    except knowledge_backend.KnowledgeVersionConflict as exc:
        raise InstructionError("instruction.conflict", str(exc), details={
            "current_version": exc.current_version, "expected_version": exc.expected_version}) from exc


def delete_detail(inv):
    kb_id = inv.argument("kb_id")
    web_resources._require_resource(kb_id, inv.caller)
    return knowledge_backend.delete_detail(kb_id, inv.caller, service=get_resource_service())


def chat_state(inv):
    kb_id = inv.argument("kb_id")
    web_resources._require_resource(kb_id, inv.caller)
    return knowledge_item_chat_backend.knowledge_item_chat_backend.get_state(inv.caller, kb_id, project_id=inv.argument("project_id", ""))


def prepare_chat(inv):
    kb_id = inv.argument("kb_id")
    web_resources._require_resource(kb_id, inv.caller)
    return knowledge_item_chat_backend.knowledge_item_chat_backend.prepare(inv.caller, kb_id, inv.argument("message", ""),
            purpose=inv.argument("purpose", "send"), project_id=inv.argument("project_id", ""))


def semantic_change(inv, action, kind):
    scope = semantic_search_jobs.resource_scope(inv.argument("resource_scope"))
    result = action(scope, inv.arguments, inv.caller)
    web_resources._notify_resource_index(resource_id=result.get("search_id", ""), resource_type="search", kind=kind)
    return result


def archive_action(operation):
    def handle(inv):
        try:
            return operation(knowledge_archive_backend.knowledge_archive_backend, inv)
        except knowledge_archive_backend.KnowledgeArchiveServiceUnavailable as exc:
            raise InstructionError("instruction.owner_unavailable", str(exc)) from exc
    return handle


HANDLERS = {
    "GetKnowledgeIndex": index,
    "GetKnowledgeItem": item,
    "GetKnowledgeGraph": graph,
    "GetKnowledgeDetail": lambda inv: resource_views.knowledge_detail(inv.argument("kb_id"), actor=inv.caller, service=get_resource_service()),
    "SaveKnowledgeDetail": save_detail,
    "DeleteKnowledgeDetail": delete_detail,
    "GetKnowledgeChat": chat_state,
    "PrepareKnowledgeChat": prepare_chat,
    "ListCatalogSemanticSearches": lambda inv: semantic_search_jobs.list_searches(semantic_search_jobs.resource_scope(inv.argument("resource_scope")), inv.caller),
    "StartCatalogSemanticSearch": lambda inv: semantic_change(inv, semantic_search_jobs.start_search, "created"),
    "RefreshCatalogSemanticSearch": lambda inv: semantic_change(inv, semantic_search_jobs.refresh_search, "updated"),
    "DeleteCatalogSemanticSearch": lambda inv: semantic_change(inv, semantic_search_jobs.delete_search, "deleted"),
    "ListKnowledgeArchives": archive_action(lambda store, inv: store.list_jobs(inv.caller, limit=inv.argument("limit", 20))),
    "GetKnowledgeArchive": archive_action(lambda store, inv: store.get_job(inv.caller, inv.argument("archive_id"))),
    "CreateKnowledgeArchive": archive_action(lambda store, inv: store.create_job(inv.caller, inv.arguments)),
    "SendKnowledgeArchiveMessage": archive_action(lambda store, inv: store.send_message(inv.caller, inv.argument("archive_id"), inv.argument("content"), message_id=inv.argument("message_id", ""), input_media=inv.argument("input_media", []))),
    "UpdateArchiveCandidates": archive_action(lambda store, inv: store.update_candidates(inv.caller, inv.argument("archive_id"), inv.argument("candidates"))),
    "GenerateArchiveDrafts": archive_action(lambda store, inv: store.generate_drafts(inv.caller, inv.argument("archive_id"))),
    "SaveArchiveDraft": archive_action(lambda store, inv: store.update_draft_content(inv.caller, inv.argument("archive_id"), inv.argument("draft_id"), inv.argument("content"))),
    "ApplyArchiveDrafts": archive_action(lambda store, inv: knowledge_archive_backend.apply_and_index(inv.caller, inv.argument("archive_id"), inv.argument("draft_ids"), notify_index=web_resources._notify_resource_index)),
    "DeleteKnowledgeArchive": archive_action(lambda store, inv: store.delete_job(inv.caller, inv.argument("archive_id"))),
}


def replay_archive(inv, refs):
    archive_id = inv.argument("archive_id") or (refs.get("job") or {}).get("archive_id")
    return knowledge_archive_backend.knowledge_archive_backend.get_job(inv.caller, archive_id)


def replay_search(inv, refs):
    scope = semantic_search_jobs.resource_scope(inv.argument("resource_scope"))
    return semantic_search_jobs.get_search(scope, inv.argument("search_id") or refs["search_id"], inv.caller)


REPLAY_VIEWS = {
    "PrepareKnowledgeChat": lambda inv, refs: chat_state(inv),
    **dict.fromkeys(("CreateKnowledgeArchive", "SendKnowledgeArchiveMessage", "UpdateArchiveCandidates",
                     "GenerateArchiveDrafts", "SaveArchiveDraft", "ApplyArchiveDrafts"), replay_archive),
    **dict.fromkeys(("StartCatalogSemanticSearch", "RefreshCatalogSemanticSearch"), replay_search),
    "SaveKnowledgeDetail": lambda inv, refs: HANDLERS["GetKnowledgeDetail"](inv),
}
