"""Resource-owned catalog operations used by the Web instruction and its replay."""
from management_portal import permission_system
from . import semantic_search_jobs as jobs


def execute(operation, arguments, *, actor, replay=False):
    if not isinstance(arguments, dict) or type(replay) is not bool:
        raise ValueError("Expected catalog search arguments and a boolean replay flag")
    actions = {
        "ListCatalogSemanticSearches": jobs.list_searches,
        "StartCatalogSemanticSearch": jobs.start_search,
        "RefreshCatalogSemanticSearch": jobs.refresh_search,
        "DeleteCatalogSemanticSearch": jobs.delete_search,
    }
    if operation not in actions and operation != "GetKnowledgeIndex":
        raise ValueError("Unknown catalog search operation")
    if not actor or not permission_system.allows(actor, operation, arguments):
        raise PermissionError("Catalog search access denied")
    if replay:
        if operation not in {"StartCatalogSemanticSearch", "RefreshCatalogSemanticSearch"}:
            raise ValueError("Unsupported catalog search replay")
        return jobs.get_search(jobs.resource_scope(arguments.get("resource_scope")),
                               arguments["search_id"], actor)
    if operation == "GetKnowledgeIndex":
        return jobs.search_view(arguments["semantic"], actor=actor, surfaces=jobs.RESOURCE_SCOPES)
    scope = jobs.resource_scope(arguments.get("resource_scope"))
    if operation == "ListCatalogSemanticSearches":
        if arguments.get("mine_only") is True:
            return jobs.list_searches(scope, actor, mine_only=True,
                                      include_search_id=arguments.get("include_search_id", ""))
        return jobs.list_searches(scope, actor)
    if operation == "StartCatalogSemanticSearch" and scope == "paper":
        arguments = {**arguments, "project": arguments.get("project_id", "")}
    return actions[operation](scope, arguments, actor)
