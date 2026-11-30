"""Portal identity, preferences, conversations, and workspace HTTP endpoints."""

from __future__ import annotations

import re
from urllib.parse import parse_qs

from management_common.feature_contributions import contributions
from management_portal.identity import user_avatar
from management_portal.resources.errors import resource_error_http_response
from management_portal.web import (
    http_auth,
    http_instance,
    http_request_body,
    http_responses,
    personal_ama,
    user_preferences,
    web_accounts,
    web_inbox,
)
from management_portal.web.http_routes import RouteDefinition
from management_portal.web.views import resident_workspace_adapter

# Instructions /api/me answers for the current User (access.allows), so pages
# show account management, execution settings and scheduler forms only to
# those the permission system lets through.  Changing the administrator list is for
# Portal 管理员 (access.user_category).  SetPermissionSystemEnabled, together with
# ActivatePermissionScheme, is always true for a
# Portal 管理员 (decision_b820faf42218 §3.1).
PAGE_INSTRUCTIONS = ("CreateUser", "GetExecutionSettings", "UpdateExecutionSettings", "SetPermissionSystemEnabled", "ActivatePermissionScheme",
                     "UpdateProviderAccount", "CreateTerminal", "ListResourceTypes", "SetResourceTypeEnabled",
                     "ListProviders", "ListProviderAccounts", "RegisterProviderAccount",
                     "DeleteProviderAccount", "DeleteModelApi",
                     "GetProviderAccountConfiguration", "UpdateProviderAccountConfiguration")
PAGE_ARGUMENTS = {"SetPermissionSystemEnabled": {"enabled": True}}


class PortalSessionHttp:
    def __init__(self):
        self.deployment = http_instance.deployment()
        self.build_id = http_instance.build_id()

    def me(self, request, _parsed, _actor):
        from management_portal import permission_system
        from management_common.principal.principal_core import actor_principal

        actor = http_auth._get_request_actor(request) or ""
        principal = actor_principal(actor)
        is_user = principal.kind == "user"
        if actor and is_user:
            # Every page reads /api/me once; it is where an existing session catches up.
            personal_ama.provision_session(actor)
        access = web_accounts._PORTAL_ACCESS.user(actor) if is_user else {}
        if is_user:
            avatar = user_avatar.get_user_avatar(actor)
        else:
            from management_portal.society_service.resident.avatar import get_existing_avatar
            avatar = get_existing_avatar(actor)
        page_arguments = {name: PAGE_ARGUMENTS.get(name) for name in PAGE_INSTRUCTIONS}
        for _feature, instructions in contributions("web.page_instructions"):
            page_arguments.update(instructions)
        for _feature, tools in contributions("web.page_tools"):
            page_arguments.update(tools)
        return http_responses._serve_json(request, 200, {
            "username": actor,
            "principal": {"kind": principal.kind, "id": actor},
            "avatar": avatar,
            "portal_deployment": self.deployment,
            "build_id": self.build_id,
            "preferences": user_preferences._portal_user_preferences(actor),
            "access": {
                # Page flags share business permissions with their ISA or application owner.
                "allows": {name: permission_system.allows(actor, name, arguments) for name, arguments in page_arguments.items()},
                "user_category": permission_system.user_category(actor) if is_user else "",
                # "open" while the permission system is off: credential and policy views hide.
                "permission_system": permission_system.mode(),
                "status": str(access.get("status") or "active"),
                "created_at": str(access.get("created_at") or ""),
            },
        })

    def knowledge_tags_binding(self, request, _parsed, _actor):
        from management_portal import permission_system
        from management_portal.resources.project_registry import KNOWLEDGE_TAGS_ID

        actor = http_auth._get_request_actor(request) or ""
        if not permission_system.allows_roles(actor, [("@viewer", "@shared")]):
            return http_responses._serve_json(request, 403, {"error": "当前身份没有读取知识标签的权限"})
        return http_responses._serve_json(request, 200, {
            "resource_id": KNOWLEDGE_TAGS_ID,
            "can_update": permission_system.allows_roles(actor, [("@admin", "@shared")]),
        })

    def operation_binding(self, request, parsed, _actor):
        from management_portal.hatg import isa_client
        from management_portal.hatg.contracts import InstructionError

        actor = http_auth._get_request_actor(request) or ""
        operation = (parse_qs(parsed.query).get("operation") or [""])[0]
        if not operation:
            return http_responses._serve_json(request, 404, {"error": "未知 Portal 运维操作"})
        try:
            binding = isa_client.call(actor, "GetPortalOperationBinding", {"operation": operation})
        except InstructionError as exc:
            return http_responses._serve_json(request, exc.http_status, {"error": str(exc)})
        return http_responses._serve_json(request, 200, binding)

    def router_preference(self, request, _parsed, _actor):
        actor = http_auth._get_request_actor(request) or ""
        return http_responses._serve_json(request, 200, {
            "ok": True, "username": actor,
            "default_deployment": self.deployment, "preference": self.deployment,
            "effective_deployment": self.deployment,
            "deployments": [{
                "id": self.deployment, "label": self.deployment.title(),
                "kind": self.deployment, "build_id": self.build_id,
            }],
        })

    def preferences_get(self, request, _parsed, _actor):
        actor = http_auth._get_request_actor(request) or ""
        return http_responses._serve_json(request, 200, {"preferences": user_preferences._portal_user_preferences(actor)})

    def preferences_post(self, request, _parsed, _actor):
        actor = http_auth._get_request_actor(request) or ""
        payload = http_request_body._read_request_json(request)
        try:
            preferences = user_preferences._set_portal_user_preferences(actor, payload)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)
        return http_responses._serve_json(request, 200, {"preferences": preferences})

    def resident_invocations_diagnostics(self, request, parsed, _actor):
        from management_portal.society_service.resident.handoff import diagnose_lineage_invocations

        query = parse_qs(parsed.query)
        try:
            if set(query) != {"lineage_id"} or len(query["lineage_id"]) != 1:
                raise ValueError("One lineage_id is required")
            result = diagnose_lineage_invocations(
                actor=http_auth._get_request_actor(request) or "",
                lineage_id=query["lineage_id"][0],
            )
            return http_responses._serve_json(request, 200, result)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})

    def conversations_get(self, request, parsed, _actor):
        actor = http_auth._get_request_actor(request) or ""
        query = parse_qs(parsed.query)
        resident_id = str((query.get("resident") or [""])[0]).strip()
        try:
            return http_responses._serve_json(request, 200, web_inbox._cached_agent_conversation_payload(
                actor, resident_id=resident_id,
                page_size=int((query.get("page_size") or ["50"])[0]),
                page_token=str((query.get("page_token") or [""])[0]),
            ))
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def chat_workspace_prepare(self, request, _parsed, _actor):
        actor = http_auth._get_request_actor(request) or ""
        try:
            return http_responses._serve_json(request, 200, resident_workspace_adapter.prepare_workspace(
                actor, http_request_body._read_request_json(request)
            ))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})

    def search_diagnostics(self, request, parsed, _actor):
        from management_portal.society_service.runtime.shared_search_diagnostics import get_search_run_diagnostics

        qs = parse_qs(parsed.query, keep_blank_values=True)
        try:
            if set(qs) - {"search_id", "generation"} or any(len(values) != 1 for values in qs.values()):
                raise ValueError("only search_id and optional generation are accepted")
            generation = qs.get("generation", [None])[0]
            if generation is not None and not re.fullmatch(r"[1-9][0-9]*", generation):
                raise ValueError("generation must be a positive integer")
            return http_responses._serve_json(request, 200, get_search_run_diagnostics(
                qs.get("search_id", [""])[0], actor=http_auth._get_request_actor(request) or "",
                generation=int(generation) if generation is not None else None,
            ))
        except Exception as exc:
            status, payload = resource_error_http_response(exc)
            return http_responses._serve_json(request, status, {"error": "Search diagnostics unavailable", "code": payload["code"]})

    def routes(self):
        """The signed-in session API: identity, preferences, conversations and diagnostics.

        ``principal_route`` declares a route Users and Residents both call.
        """
        from management_portal.web.http_account_directories import account_directories
        return (
            RouteDefinition("GET", "/api/management/account-directories", account_directories, "portal-portal-get"),
            RouteDefinition("GET", "/api/portal-operations", self.operation_binding, "portal-portal-get"),
            RouteDefinition("GET", "/api/management/knowledge-tags", self.knowledge_tags_binding, "portal-portal-get"),
            http_auth._principal_route("GET", "/api/me", self.me, "portal-portal-get"),
            http_auth._principal_route("GET", "/__portal_router/preference", self.router_preference, "portal-portal-get"),
            http_auth._principal_route("GET", "/api/preferences", self.preferences_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/resident-invocations/diagnostics", self.resident_invocations_diagnostics, "portal-portal-get"),
            http_auth._principal_route("GET", "/api/agent-conversations", self.conversations_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/searches/diagnostics", self.search_diagnostics, "portal-searches"),
            http_auth._principal_route("POST", "/api/preferences", self.preferences_post, "portal-portal-post"),
            RouteDefinition("POST", "/chat-workspace/api/prepare", self.chat_workspace_prepare, "portal-portal-post"),
        )
