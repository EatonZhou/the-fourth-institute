"""HTTP request handling for Agent Status and account resident controls."""

from __future__ import annotations

from urllib.parse import parse_qs

from management_portal.web import http_auth, http_responses, web_clients, web_read_caches
from management_portal.web.views import agent_status_backend
from management_portal.web.http_routes import RouteDefinition


def account_residents(request, parsed, actor):
    query = parse_qs(parsed.query)
    account_id = str((query.get("account_id") or [""])[0])
    scope = str((query.get("account_scope") or ["execution"])[0])
    try:
        options = {"account_scope": scope} if scope != "execution" else {}
        result = web_clients.resident_api.get_account_resident_summary(account_id, actor=actor, **options)
    except PermissionError as exc:
        return http_responses._serve_json(request, 403, {"error": str(exc)})
    except (KeyError, ValueError) as exc:
        return http_responses._serve_json(request, 400, {"error": str(exc)})
    except Exception:
        return http_responses._serve_unavailable_json(request)
    return http_responses._serve_json(request, 200, result)


def summary(request, _parsed, actor):
    return http_responses._serve_json(request, 200, web_read_caches._cached_agent_status_summary(actor))


def usage(request, _parsed, actor):
    return http_responses._serve_json(request, 200, agent_status_backend.get_token_usage_summary(actor))


def active_agents(request, _parsed, actor):
    return http_responses._serve_json(request, 200, web_read_caches._cached_active_agents(actor))


def scheduled_triggered(request, parsed, actor):
    query = parse_qs(parsed.query)
    result = web_read_caches._cached_scheduled_triggered_status(
        actor, fresh=(query.get("fresh") or [""])[0] == "1",
        refresh=(query.get("refresh") or [""])[0] == "1",
    )
    return http_responses._serve_json(request, 200, result)


def refresh(request, _parsed, actor):
    return http_responses._serve_json(request, 200, agent_status_backend.get_agent_status_summary(actor, force_refresh=True))


def refresh_usage(request, _parsed, actor):
    return http_responses._serve_json(request, 200, agent_status_backend.get_token_usage_summary(actor, force_refresh=True))


def routes():
    return (
        RouteDefinition("GET", "/api/agent-status/account-residents", account_residents, "portal-agent-status"),
        http_auth._principal_route("GET", "/api/agent-status", summary, "portal-agent-status"),
        RouteDefinition("GET", "/api/agent-status/usage", usage, "portal-agent-status"),
        RouteDefinition("GET", "/api/agent-status/active-agents", active_agents, "portal-agent-status"),
        RouteDefinition("GET", "/api/agent-status/scheduled-triggered", scheduled_triggered, "portal-agent-status"),
        RouteDefinition("POST", "/api/agent-status/refresh", refresh, "portal-agent-status"),
        RouteDefinition("POST", "/api/agent-status/usage/refresh", refresh_usage, "portal-agent-status"),
    )

