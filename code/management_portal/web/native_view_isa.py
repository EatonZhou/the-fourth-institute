"""Actor-bound native page projections at their Web owner."""
from management_portal.hatg.contracts import InstructionError
from management_portal.hatg.declarations import page_arguments, offset_cursor
from management_portal.permission_system.access.portal_access_control import list_users
from . import web_clients, web_read_caches
from .views import account_avatars, agent_status_backend, resident_chat_projection, resident_recommendation_backend, resident_sidebar_backend
from .views.resident_discovery_client import ResidentDiscoveryClient

from .http_principal_backpack import _backpack
from . import user_preferences
from management_portal.identity import presentation_store as portal_ui_state
from .web_resources import _resource_reference_payload, resource_reference_rows
from management_portal.resources import resource_favorites


def get_resource_reference(inv):
    args = inv.arguments
    if ("address" in args) == ("addresses" in args):
        raise ValueError("supply exactly one of address or addresses")
    if "addresses" in args:
        return {"items": [row.get("reference") for row in resource_reference_rows(args["addresses"], inv.caller)]}
    if not isinstance(args["address"], str) or not args["address"].strip():
        raise ValueError("address must be a nonempty string")
    return _resource_reference_payload(args["address"], inv.caller)


def list_associations(inv):
    namespace = inv.argument("namespace").strip()
    return {"namespace": namespace, "items": portal_ui_state.get_portal_ui_state_store().list(inv.caller, namespace)}


def put_association(inv):
    portal_ui_state.require_mutable_namespace(inv.argument("namespace"))
    return {"association": portal_ui_state.get_portal_ui_state_store().put(inv.caller, **inv.arguments)}


def remove_association(inv):
    portal_ui_state.require_mutable_namespace(inv.argument("namespace"))
    return {"removed": portal_ui_state.get_portal_ui_state_store().remove(inv.caller, **inv.arguments)}


def navigation_pages(inv):
    from .serve_management_portal import _PORTAL_HTTP_ROUTES

    return {"paths": _PORTAL_HTTP_ROUTES.page_paths()}


HANDLERS = {
    "GetPortalPreferences": lambda inv: {"preferences": user_preferences._portal_user_preferences(inv.caller)},
    "UpdatePortalPreferences": lambda inv: {"preferences": user_preferences._set_portal_user_preferences(inv.caller, inv.arguments)},
    "ListUIAssociations": list_associations,
    "PutUIAssociation": put_association,
    "RemoveUIAssociation": remove_association,
    "GetResourceReference": get_resource_reference,
    "ListResourceFavorites": lambda inv: resource_favorites.list_favorites(inv.caller, resource_reference_rows),
    "SetResourceFavorite": lambda inv: resource_favorites.set_favorite(inv.caller, reference=_resource_reference_payload, **inv.arguments),
    "ListNavigationPages": navigation_pages,
}


def backpack_principals(inv):
    page = _backpack().catalog(inv.caller, **page_arguments(inv.arguments))
    if page["has_more"] and page["residents"]:
        return {**page, "next_cursor": offset_cursor(page["offset"] + len(page["residents"]))}
    return page


def display_avatar(inv):
    kind = inv.argument("kind")
    args = inv.arguments
    include_title = args.get("include_title", True)
    if ("id" in args) == ("ids" in args):
        raise ValueError("supply exactly one of id or ids")
    if "ids" in args:
        if kind != "principal":
            return {"items": account_avatars.scopes(kind, args["ids"])}
        return {"items": account_avatars.principals(args["ids"], include_title=include_title)}
    target = args["id"]
    if not isinstance(target, str) or not target:
        raise ValueError("id must be a nonempty string")
    if kind == "principal":
        return account_avatars.principal(target, include_title=include_title)
    return account_avatars.scope(kind, target)


def favorite_statuses(inv):
    from management_portal.resources.principal_favorites import project_favorite_statuses

    return project_favorite_statuses(inv.caller, user_preferences._lineage_favorite_payload(inv.caller))


def runtime_catalog(inv):
    resident_id = inv.argument("resident_id")
    route = web_clients.resident_api.get_resident_runtime_route(resident_id, inv.caller) if resident_id else {}
    from management_portal.execution.accounts.backends import offered
    # The accounts offered are those the Resident being configured may use; a new Resident is offered its creator's.
    return offered(resident_id or inv.caller, web_clients.execution_api.runtime_catalog(
        account_id=route.get("account_id") or inv.argument("account_id", ""),
        backend=route.get("backend") or inv.argument("backend", ""),
        include_backends=inv.argument("include_backends", False),
    ))


def account_residents(inv):
    scope = inv.argument("account_scope", "execution")
    try:
        return web_clients.resident_api.get_account_resident_summary(
            inv.argument("account_id"), actor=inv.caller, **({"account_scope": scope} if scope != "execution" else {}))
    except (KeyError, ValueError) as exc:
        raise ValueError(str(exc)) from exc
    except PermissionError:
        raise
    except Exception as exc:
        raise InstructionError("instruction.owner_unavailable", "账户状态暂不可用") from exc


def agent_usage_summary(inv):
    snapshot = agent_status_backend.get_token_usage_summary(inv.caller, force_refresh=inv.argument("refresh", False))
    version = snapshot.get("snapshot_version")
    # The same version can still report a refresh in progress, failure or cooldown.
    if version and version == inv.argument("known_snapshot_version") and snapshot.get("windows"):
        status = {key: snapshot[key] for key in (
            "actor", "snapshot_version", "status", "refreshing", "refresh_error", "cache_ttl_seconds",
            "manual_refresh_skipped", "manual_refresh_retry_after_seconds",
        ) if key in snapshot}
        return {**status, "not_modified": True}
    return snapshot


def chat_projection(inv):
    return resident_chat_projection.project_session(
        web_clients.resident_api.get_resident_session_projection(inv.argument("resident_id"), inv.caller), inv.caller)




HANDLERS.update({
    "GetPortalAvatarSettings": lambda inv: account_avatars.settings(inv.caller),
    "GetDisplayAvatar": display_avatar,
    "ListMentionPrincipals": lambda inv: {"items": list_users()},
    "ListBackpackPrincipals": backpack_principals,
    "GetPrincipalBackpack": lambda inv: _backpack().detail(inv.caller, inv.argument("principal")),
    "GetAgentStatusSummary": lambda inv: web_read_caches._cached_agent_status_summary(inv.caller),
    "RefreshAgentStatusSummary": lambda inv: agent_status_backend.get_agent_status_summary(inv.caller, force_refresh=True),
    "GetAgentUsageSummary": agent_usage_summary,
    "GetActiveAgentOverview": lambda inv: web_read_caches._cached_active_agents(inv.caller),
    "GetScheduledTriggerOverview": lambda inv: web_read_caches._cached_scheduled_triggered_status(inv.caller, fresh=inv.argument("fresh", False), refresh=inv.argument("refresh", False)),
    "GetAccountResidentOverview": account_residents,
    "GetResidentRuntimeCatalog": runtime_catalog,
    "GetResidentSidebar": lambda inv: resident_sidebar_backend.cached_snapshot(inv.caller),
    "GetResidentShortcuts": lambda inv: resident_sidebar_backend.shortcuts(inv.caller),
    "GetResidentNavigationTarget": lambda inv: web_clients.resident_api.resolve_resident_identity(inv.argument("resident_id"), inv.caller),
    "GetResidentChatProjection": chat_projection,
    "GetNavigationFavoriteStatuses": favorite_statuses,
    "SearchResidentDiscoveries": lambda inv: ResidentDiscoveryClient().search(actor=inv.caller, query=inv.argument("query"), limit=inv.argument("limit", 8), resident_ids=inv.argument("resident_ids")),
    "StartResidentRecommendation": lambda inv: resident_recommendation_backend.start_recommendation(actor=inv.caller, query=inv.argument("query"), limit=inv.argument("limit", 5), resident_ids=inv.argument("resident_ids"), client=ResidentDiscoveryClient()),
    "GetLatestResidentRecommendation": lambda inv: resident_recommendation_backend.latest_recommendation(actor=inv.caller),
    "GetResidentRecommendationResult": lambda inv: resident_recommendation_backend.recommendation_result(actor=inv.caller, **inv.arguments),
})


def linked_file(inv):
    from .http_agent_workbench import read_link_file
    try:
        return read_link_file(inv.argument("path"), inv.caller, meta_only=inv.argument("meta_only", False))
    except PermissionError as exc:
        raise PermissionError("file access denied") from exc


def tool_settings(inv):
    from management_portal.execution.shared import tool_settings as settings
    return settings.view(inv.context, inv.argument("resident_id"))


def watchboard(inv):
    from management_portal.watchboards import service
    return service.project(web_clients.resident_api.get_resident_watchboard(inv.argument("resident_id"), inv.caller), inv.caller)


def watchboard_action(inv):
    from management_portal.watchboards import service
    return service.action(inv.argument("resident_id"), inv.caller, inv.argument("application_id"), inv.argument("operation"), inv.argument("args", {}))


def conversation_page(inv):
    from .web_inbox import _agent_conversation_payload
    args = page_arguments(inv.arguments, token=True)
    page = _agent_conversation_payload(inv.caller, **args)
    if page.get("next_page_token"):
        return {**page, "next_cursor": page["next_page_token"]}
    return page


def daily_news(inv):
    from . import http_overview as overview
    editions = overview.daily_news_editions()
    edition = inv.argument("edition", next(iter(editions), ""))
    if edition and edition not in editions:
        raise ValueError(f"unknown Daily News edition: {edition}")
    return overview._daily_news_payload(edition, editions=editions)


HANDLERS.update({
    "GetResidentToolSettings": tool_settings,
    "ReadLinkedWorkspaceFile": linked_file,
    "GetResidentRestartOptions": lambda inv: web_clients.resident_api.get_resident_restart_options(inv.argument("resident_id"), inv.caller),
    "GetResidentWatchboard": watchboard,
    "RunWatchboardApplicationAction": watchboard_action,
    "ListResidentForwardTargets": lambda inv: web_clients.resident_api.list_resident_forward_targets(inv.caller, **inv.arguments),
    "GetLineageDirectory": lambda inv: web_clients.lineage_domain.list_lineages(inv.caller, **inv.arguments),
    "GetLineageNodeMessageCounts": lambda inv: web_clients.lineage_domain.get_node_message_counts(inv.argument("lineage_id"), inv.caller),
    "GetLineageNodeMetadata": lambda inv: web_clients.lineage_domain.get_lineage_node_metadata(inv.argument("lineage_id"), inv.argument("resident_id"), inv.caller),
    "GetConversationIndexPage": conversation_page,
    "GetDailyNews": daily_news,
})
