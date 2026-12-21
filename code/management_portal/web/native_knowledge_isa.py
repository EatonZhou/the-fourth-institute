"""Knowledge projections for the signed-in native page."""
from knowledge_board_lan import knowledge_backend
from management_portal.hatg.contracts import InstructionError
from management_portal.resource_pages import KNOWLEDGE_DETAILS
from management_portal.hatg.declarations import page_arguments, offset_cursor
from management_portal.resources import get_resource_service, resource_views
from . import knowledge_item_chat_backend, web_resources


def index(inv):
    args = page_arguments(inv.arguments)
    result = resource_views.knowledge_index(
        active_only=inv.argument("active_only", True), semantic_search_id=inv.argument("semantic", ""),
        offset=args.get("offset", 0), limit=inv.argument("limit"), refresh=inv.argument("refresh", False),
        excluded_resource_types=KNOWLEDGE_DETAILS if inv.argument("exclude_specialized") else (),
        actor=inv.caller, service=get_resource_service())
    page = result["page"]
    if page["has_more"]:
        return {**result, "next_cursor": offset_cursor(page["next_offset"])}
    return result


def item(inv):
    kb_id = inv.argument("kb_id")
    service = get_resource_service()
    if service.validate_id(kb_id).resource_type == "article":
        return service.article_knowledge_item(kb_id, actor=inv.caller)
    return resource_views.knowledge_item(kb_id, service=service, actor=inv.caller)


def graph(inv):
    return get_resource_service().knowledge_graph(
        kb_id=inv.argument("kb_id"), refresh=inv.argument("refresh", False), actor=inv.caller,
    )


def save_detail(inv):
    web_resources._require_resource(inv.argument("kb_id").partition("/")[0], inv.caller)
    if "text" in inv.arguments and not isinstance(inv.argument("text"), str):
        raise ValueError("Knowledge text must be a string")
    try:
        return knowledge_backend.save_detail(inv.arguments, inv.caller, service=get_resource_service(), notify_index=web_resources._notify_resource_index)
    except knowledge_backend.KnowledgeVersionConflict as exc:
        raise InstructionError("instruction.conflict", str(exc), details={
            "current_version": exc.current_version, "expected_version": exc.expected_version}) from exc


def delete_detail(inv):
    return get_resource_service().delete_knowledge_detail(inv.argument("kb_id"), actor=inv.caller)


def chat_state(inv):
    kb_id = inv.argument("kb_id")
    web_resources._require_resource(kb_id, inv.caller)
    return knowledge_item_chat_backend.knowledge_item_chat_backend.get_state(inv.caller, kb_id, project_id=inv.argument("project_id", ""))


def prepare_chat(inv):
    kb_id = inv.argument("kb_id")
    web_resources._require_resource(kb_id, inv.caller)
    return knowledge_item_chat_backend.knowledge_item_chat_backend.prepare(inv.caller, kb_id, inv.argument("message", ""),
            purpose=inv.argument("purpose", "send"), project_id=inv.argument("project_id", ""))


def semantic_change(inv, kind):
    result = get_resource_service().catalog_search(inv.name, inv.arguments, actor=inv.caller)
    web_resources._notify_resource_index(resource_id=result.get("search_id", ""), resource_type="search", kind=kind)
    return result




HANDLERS = {
    "GetKnowledgeIndex": index,
    "GetKnowledgeItem": item,
    "GetKnowledgeGraph": graph,
    "GetKnowledgeDetail": lambda inv: resource_views.knowledge_detail(inv.argument("kb_id"), actor=inv.caller, service=get_resource_service()),
    "SaveKnowledgeDetail": save_detail,
    "DeleteKnowledgeDetail": delete_detail,
    "GetKnowledgeChat": chat_state,
    "PrepareKnowledgeChat": prepare_chat,
    "ListCatalogSemanticSearches": lambda inv: get_resource_service().catalog_search(inv.name, inv.arguments, actor=inv.caller),
    "StartCatalogSemanticSearch": lambda inv: semantic_change(inv, "created"),
    "RefreshCatalogSemanticSearch": lambda inv: semantic_change(inv, "updated"),
    "DeleteCatalogSemanticSearch": lambda inv: semantic_change(inv, "deleted"),
}




def replay_search(inv, refs):
    return get_resource_service().catalog_search(inv.name, {
        **inv.arguments, "search_id": inv.argument("search_id") or refs["search_id"],
    }, actor=inv.caller, replay=True)


REPLAY_VIEWS = {
    "PrepareKnowledgeChat": lambda inv, refs: chat_state(inv),
    **dict.fromkeys(("StartCatalogSemanticSearch", "RefreshCatalogSemanticSearch"), replay_search),
    "SaveKnowledgeDetail": lambda inv, refs: HANDLERS["GetKnowledgeDetail"](inv),
}
