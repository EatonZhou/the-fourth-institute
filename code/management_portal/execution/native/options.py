"""Translate the common runtime envelope only at the native adapter boundary.

Resident supplies settings, filesystem authorization and canonical identity.
Native SDK names and permission switches never belong in that envelope.
"""

from management_portal.execution.accounts.selection_contract import QUOTA_SETTINGS
from dataclasses import replace
from management_common.portal.paths import path as portal_path
from pathlib import Path
import json
from uuid import UUID
import hashlib
import os
from collections.abc import Mapping
from typing import Any

from management_portal.execution.resident.shell_environment import resident_session_environment

from ..providers.catalog import NATIVE_COMMANDS


class NativeOptions:
    # The slash commands this adapter's handler answers: Portal's own handler
    # (``resident_session_backend_domain``) unless ``handle_native_command``
    # answers them.  A Provider offers only what it declares, and every
    # command it offers must be one of these.
    slash_commands = frozenset({"status", "model", "permissions", "compact"})
    permission_labels = {}
    native_permission_modes = {}
    default_permission_preset = ""
    # One native server process runs the shells of several Residents, so the
    # Workspace path variables reach them through a per-Resident file.
    shared_shell_server = False

    def continuation_process_ready(self, route):
        # Session-local processes start on demand when the request is submitted.
        return True

    def prepare_session_reset(self, read_binding, route, settings, *, cwd=None):
        return {}

    def session_replacement(self, metadata, key):
        return metadata.get(key)

    def capabilities(self, definition):
        # The Harness features this Backend can run follow from what its
        # Adapter can do; no Backend lists features by hand.
        from ..harness.capabilities import available_feature_ids
        harness = definition.harness_capabilities()
        return {"schema": "tfi.runtime-capabilities",
                "settings": list(definition.runtime_settings),
                "operations": sorted(definition.operations),
                "permission_presets": list(self.permission_labels), "permission_labels": dict(self.permission_labels),
                "default_permission_preset": self.default_permission_preset,
                "default_permission_label": self.permission_labels.get(self.default_permission_preset, ""),
                "harness_capabilities": sorted(harness),
                "harness_features": available_feature_ids(harness)}

    def native_permission_mode(self, settings):
        preset = str(settings.get("permission_preset") or self.default_permission_preset)
        return self.native_permission_modes[preset]

    def validate_requested_fields(self, definition, updates):
        capabilities = self.capabilities(definition)
        fields = set(capabilities["settings"]) | {"prompt_injection", "allow_subagents", "allow_request_permission", "agent_harness", "prompt_context", "backend_options", "account_selection", *QUOTA_SETTINGS}
        from ..resident.configuration import normalize_configuration_settings
        normalize_configuration_settings(updates, definition.provider)
        # The switch exists only where the model can start subagents; off is no change elsewhere.
        if updates.get("allow_subagents") is True and "subagents" not in capabilities["harness_capabilities"]:
            raise ValueError(f"{definition.label} does not let its model start subagents")
        if capabilities["permission_presets"]:
            fields.add("permission_preset")
        unsupported = set(updates) - fields
        if unsupported:
            raise ValueError(f"{definition.label} does not support settings: {', '.join(sorted(unsupported))}")
        preset = str(updates.get("permission_preset") or "")
        if preset and preset not in capabilities["permission_presets"]:
            raise ValueError(f"{definition.label} does not support permission preset {preset!r}")
        return fields

    def handle_native_command(self, content, settings, **context):
        return None

    def defaults(self, definition, record):
        # The settings modules load the Harness; a Worker imports them only when it runs a turn.
        from ..resident import runtime_settings as resident_runtime_settings
        settings = resident_runtime_settings.now_settings(
            model=str(record.get("model") or ""), reasoning_effort="", service_tier="", permissions="",
            approvals_reviewer="", approval_policy="", backend=definition.provider,
            permission_preset=self.default_permission_preset)
        settings.update(allow_subagents=definition.subagents_by_default)
        return settings

    def reconcile(self, definition, route, settings):
        catalog = definition.catalog(route)
        model = settings.get("model") or catalog["default_model"]
        if model not in catalog["models"]:
            model = catalog["default_model"]
        effort = settings.get("reasoning_effort", "")
        if effort not in catalog.get("efforts_by_model", {}).get(model, []):
            effort = ""
        return {**settings, "model": model, "reasoning_effort": effort}

    def validate_updates(self, definition, route, current, updates):
        fields = self.validate_requested_fields(definition, updates)
        if not {"model", "reasoning_effort"}.intersection(updates):
            return dict(updates)
        existing = current if isinstance(current, dict) else {}
        model = str(updates.get("model", existing.get("model", "")))
        effort = str(updates.get("reasoning_effort", existing.get("reasoning_effort", "")))
        if effort and "reasoning_effort" not in updates:
            # A model switch keeps the current effort; a model without it needs
            # the caller's explicit choice (decision_8b2fa224616b).
            model, _ = definition.validate_settings(route, model)
            offered = definition.catalog(route).get("efforts_by_model", {}).get(model, [])
            if effort not in offered:
                raise ValueError(f"{model!r} does not offer reasoning effort {effort!r}; "
                                 f"set reasoning_effort with the model to one of {['', *offered]}")
        model, effort = definition.validate_settings(route, model, effort)
        result = {**updates, "model": model}
        if "reasoning_effort" in fields:
            result["reasoning_effort"] = effort
        return result

    def prepare(self, invocation):
        raw = invocation.request.runtime_options
        if "runtime_settings" not in raw:
            return invocation
        options = dict(raw)
        settings = options.pop("runtime_settings")
        options.pop("authorization_scope", None)
        from ..providers.catalog import AGENT_PROVIDERS
        definition = AGENT_PROVIDERS[invocation.request.provider]
        route = invocation.session.backend_route_id or options.get("provider_profile") or definition.unqualified_route()
        # Saved settings are translated here, not re-discovered against a live
        # model catalog. Empty models retain the native Provider's default.
        model, effort = settings.get("model", ""), settings.get("reasoning_effort", "")
        options.update(model=model, effort=effort, provider_profile=route)
        options["config_dir"] = str(native_config_dir(
            definition.provider, options.pop("runtime_root", ""),
            invocation.request.session.binding_id or invocation.request.execution_id,
        ))
        options = self.native_options(options, settings)
        return replace(invocation, request=replace(invocation.request, runtime_options=options))

    def native_options(self, options, settings):
        return options


def native_config_dir(provider: str, runtime_root: str, session_key: str) -> Path:
    """The configuration directory of a native session that no account owns.

    A Resident's requests name its runtime directory; other callers' sessions
    get one Portal keeps per binding.
    """

    if runtime_root:
        return Path(runtime_root) / provider / "config"
    root = portal_path("provider-state") / "agent-config"
    return root / hashlib.sha256(session_key.encode()).hexdigest() / provider / "config"


def claude_route_config_dir(route: str) -> Path | None:
    """Select the directory from the bound registration's account kind."""
    from management_portal.execution.providers import claude_provider_catalog as catalog

    profile = catalog.profile(route)
    return catalog.config_directory(profile) if catalog.is_native(profile) else None


from ..providers.claude import permissions as claude_permissions


class ClaudeOptions(NativeOptions):
    def continuation_process_ready(self, route):
        from ..providers.claude_code_client import ClaudeCodeUnavailable, shared_client
        try:
            shared_client(route).health()
        except ClaudeCodeUnavailable:
            return False
        return True

    def bound_session_command(self, command, argument, params, settings):
        from ..providers.claude_code_client import shared_client

        if command == "rewind":
            params["message_id"] = str(UUID(argument))
        result = shared_client(params["provider_profile"]).session_command(command, params)
        return json.dumps(result, ensure_ascii=False, indent=2)

    permission_labels = {"restricted": "Restricted", "full-access": "Full Access"}
    native_permission_modes = claude_permissions.MODES
    default_permission_preset = claude_permissions.DEFAULT_PRESET

    def native_options(self, options, settings):
        config_dir = claude_route_config_dir(options["provider_profile"])
        if config_dir is not None:
            options["config_dir"] = str(config_dir)
        options["permission_mode"] = self.native_permission_mode(settings)
        return options


class CodexOptions(NativeOptions):
    def capabilities(self, definition):
        return {**super().capabilities(definition), "sleep_tool": True}

    def continuation_process_ready(self, route):
        from ..providers.codex_app_server_host import connect_transport
        from ..accounts.adapters import CodexRoutes
        routes = CodexRoutes()
        account = routes.get(route) if route else routes.default_for_new_session()
        try:
            connect_transport(account.socket_path, timeout=2).close()
            return True
        except (ConnectionError, FileNotFoundError, TimeoutError):
            return False

    def bound_session_command(self, command, argument, params, settings):
        from ..accounts.adapters import CodexRoutes
        from ..providers.codex_app_server_client import client_for_socket

        method = {"rename": "thread/name/set", "archive": "thread/archive", "unarchive": "thread/unarchive"}[command]
        payload = {"threadId": params["session_id"]}
        if command == "rename":
            payload["name"] = argument
        client_for_socket(CodexRoutes().get(params["provider_profile"]).socket_path).request(method, payload)
        return f"/{command} 已完成。"

    def session_replacement(self, metadata, key):
        if (metadata.get("fork_context_input") or {}).get("segments"):
            return metadata.get(key)
        return None

    @staticmethod
    def runtime_options(
        overrides: Mapping[str, object],
        *,
        default_sandbox: str = "",
        allow_subagents: bool | None = None,
        agent_harness: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        """Translate normalized Portal settings to the Codex Backend contract."""

        permissions = str(overrides.get("permissions") or "").strip()
        sandbox = str(overrides.get("sandbox") or "").strip()
        if not permissions and not sandbox:
            sandbox = str(default_sandbox or "").strip()
        approval_policy = str(overrides.get("approval_policy") or "").strip()
        if not approval_policy and (
            sandbox == "danger-full-access"
            or permissions == ":danger-full-access"
        ):
            approval_policy = "never"

        options: dict[str, Any] = {
            key: value
            for key, value in {
                "model": str(overrides.get("model") or "").strip(),
                "effort": str(overrides.get("reasoning_effort") or "").strip(),
                "service_tier": str(overrides.get("service_tier") or "").strip(),
                # Omit collaboration mode when the caller did not select one.
                # Codex treats an explicit "default" mode as a configured native
                # collaboration mode, which requires an explicit model.  Absence
                # means to use the backend's normal model and mode defaults.
                "collaboration_mode": str(
                    overrides.get("collaboration_mode") or ""
                ).strip(),
                "permissions": permissions,
                "sandbox": sandbox,
                "approval_policy": approval_policy,
                "approvals_reviewer": str(
                    overrides.get("approvals_reviewer") or ""
                ).strip(),
            }.items()
            if value
        }
        if allow_subagents is not None:
            options["allow_subagents"] = bool(allow_subagents)
        if agent_harness is not None:
            options["agent_harness"] = dict(agent_harness)
        return options

    @staticmethod
    def workspace_write_policy(options: dict[str, Any], scope: object) -> dict[str, Any]:
        """Codex's workspace tier writes only its cwd; add every Workspace the turn binds for writing.

        The named ``:workspace`` profile cannot name extra roots, so the tier is
        sent as the equivalent ``workspaceWrite`` policy with ``writableRoots``.
        Read-only bindings stay readable: the policy reads the whole host.
        """
        permissions = str(options.get("permissions") or "")
        sandbox = str(options.get("sandbox") or "")
        if "sandbox_policy" in options or not (permissions == ":workspace" or (not permissions and sandbox == "workspace-write")):
            return options
        paths = scope.get("paths") if isinstance(scope, Mapping) else None
        roots = list(dict.fromkeys(
            row["path"] for row in paths or ()
            if isinstance(row, Mapping) and row.get("source") == "workspace_binding" and row.get("access") == "write"
            and isinstance(row.get("path"), str) and os.path.isabs(row["path"])
        ))
        if not roots:
            return options
        out = {key: value for key, value in options.items() if key not in {"permissions", "sandbox"}}
        out["sandbox_policy"] = {"type": "workspaceWrite", "writableRoots": roots, "networkAccess": False}
        return out

    # Codex's own handler (``codex_runtime_settings.handle_codex_native_command``) answers every one.
    slash_commands = frozenset(NATIVE_COMMANDS)
    permission_labels = {"read-only": "Read Only", "ask": "Ask", "auto-review": "Auto-review", "full-access": "Full Access"}
    default_permission_preset = "full-access"

    def handle_native_command(self, content, settings, **context):
        text = str(content or "").strip()
        parts = text[1:].split() if text.startswith("/") else []
        command = parts[0].casefold() if parts else ""
        if command not in self.slash_commands:
            return {"handled": False}
        from ..providers.codex import runtime_settings as codex_runtime_settings
        # Status, permissions and other local controls work before any AI is
        # connected. Only the model picker/validator reads an account catalog.
        account_route = context.pop("account_route")
        context["account_id"] = account_route() if command == "model" else ""
        return codex_runtime_settings.handle_codex_native_command(content, settings, **context)

    def defaults(self, definition, record):
        from ..resident import runtime_settings as resident_runtime_settings
        names = {"model": "MODEL", "reasoning_effort": "EFFORT", "service_tier": "SERVICE_TIER",
                 "permissions": "PERMISSION_PROFILE", "approvals_reviewer": "APPROVALS_REVIEWER"}
        defaults = {key: os.getenv("RESIDENT_AGENT_CODEX_" + suffix, "").strip() for key, suffix in names.items()}
        settings = resident_runtime_settings.now_settings(
            **defaults, sandbox="" if defaults["permissions"] else "danger-full-access", backend=definition.provider,
        )
        settings.update(allow_subagents=definition.subagents_by_default)
        return settings

    def reconcile(self, definition, route, settings):
        from ..providers.codex import runtime_settings as codex_runtime_settings
        return codex_runtime_settings.resolve_codex_runtime_configuration(settings, account_id=route)

    def validate_updates(self, definition, route, current, updates):
        from ..providers.codex import runtime_settings as codex_runtime_settings
        self.validate_requested_fields(definition, updates)
        return codex_runtime_settings.validate_codex_runtime_updates(current, updates, account_id=route)

    def prepare(self, invocation):
        from ..providers.codex import runtime_settings as codex_runtime_settings
        raw = dict(invocation.request.runtime_options)
        environment = raw.pop("resident_environment", {})
        if "runtime_settings" not in raw:
            if not environment:
                return invocation
            options = raw
        else:
            settings = raw.pop("runtime_settings")
            scope = raw.pop("authorization_scope", None)
            from ..providers.catalog import AGENT_PROVIDERS
            options = {} if settings.get("inherit_session_runtime") else self.runtime_options(
                codex_runtime_settings.codex_cli_overrides(settings), default_sandbox="danger-full-access",
                allow_subagents=raw.get("allow_subagents", AGENT_PROVIDERS["codex"].subagents_by_default),
                agent_harness=raw.get("agent_harness"),
            )
            options.update(raw)
            options["sleep_tool"] = settings.get("backend_options", {}).get("sleep_tool", False)
            options = self.workspace_write_policy(options, scope)
        if environment:
            overrides = dict(options.get("config_overrides") or {})
            overrides["shell_environment_policy.set"] = {**overrides.get("shell_environment_policy.set", {}), **environment}
            options["config_overrides"] = overrides
        return replace(invocation, request=replace(invocation.request, runtime_options=options))


KIMI_RESIDENT_TOOLS = ["Read", "Write", "Edit", "Grep", "Glob", "Bash", "TaskList", "TaskOutput", "TaskStop",
    "CronCreate", "CronList", "CronDelete", "ReadMediaFile", "TodoList", "Skill", "WebSearch", "Agent",
    "AgentSwarm", "FetchURL", "EnterPlanMode", "ExitPlanMode", "CreateGoal", "GetGoal", "SetGoalBudget", "UpdateGoal", "mcp__*"]
# The tools with which Kimi Code's model starts subagents.
KIMI_SUBAGENT_TOOLS = frozenset({"Agent", "AgentSwarm"})


def kimi_text_only(options):
    constraints = options.get('execution_constraints')
    if constraints is None: return False
    if (not isinstance(constraints, Mapping) or constraints.keys() - {"version"} != {"text_only", "context"}
            or constraints["text_only"] is not True or constraints["context"] != "fresh"):
        raise ValueError('Unsupported Kimi execution constraints')
    return True


class OpenCodeOptions(NativeOptions):
    def bound_session_command(self, command, argument, params, settings):
        from ..providers.opencode_client import shared_client

        result = shared_client().session_command(command, params, argument)
        return json.dumps(result, ensure_ascii=False, indent=2)


class DshOptions(NativeOptions):
    def bound_session_command(self, command, argument, params, settings):
        from ..providers.dsh_client import shared_client
        from ..resident.mcp_projection import projected_mcp

        identity = params["resident_environment"]
        params["mcp_projection"] = projected_mcp(identity.get("PORTAL_RESIDENT_ID", ""), "dsh",
                                                 {"runtime_settings": settings})
        result = shared_client().session_goal(params, argument)
        return json.dumps(result, ensure_ascii=False, indent=2)


class KimiOptions(NativeOptions):
    def continuation_process_ready(self, route):
        from ..providers.kimi_account_runtime import continuation_process_ready
        return continuation_process_ready(route)

    permission_labels = {"manual": "Manual", "full-access": "Full Access"}
    native_permission_modes = {"manual": "manual", "full-access": "yolo"}
    default_permission_preset = "full-access"
    shared_shell_server = True

    def prepare(self, invocation):
        options = dict(invocation.request.runtime_options)
        restricted = kimi_text_only(options)
        if "runtime_settings" not in options:
            if restricted:
                options.update(tools=[], permission_mode='manual')
                return replace(invocation, request=replace(invocation.request, runtime_options=options))
            return invocation
        settings = options.pop("runtime_settings")
        options.pop("authorization_scope", None)
        tools = KIMI_RESIDENT_TOOLS
        from ..providers.catalog import AGENT_PROVIDERS
        if not AGENT_PROVIDERS["kimi"].allows_subagents(options):
            tools = [tool for tool in tools if tool not in KIMI_SUBAGENT_TOOLS]
        route = invocation.session.backend_route_id or options.get("provider_profile") or ""
        model = settings.get("model", "")
        options.update(model=model, provider_profile=route, permission_mode=self.native_permission_mode(settings),
                       tools=list(tools))
        if restricted: options.update(tools=[], permission_mode='manual')
        return replace(invocation, request=replace(invocation.request, runtime_options=options))


def prepare_invocation(invocation):
    from ..providers import catalog as provider_catalog
    request = invocation.request
    definition = provider_catalog.AGENT_PROVIDERS[request.provider]
    adapter = definition.runtime_adapter()
    if "resident_environment" in request.runtime_options:
        environment = resident_session_environment(request.runtime_options["resident_environment"])
        options = {**request.runtime_options, "resident_environment": environment}
        invocation = replace(invocation, request=replace(request, runtime_options=options))
        if getattr(adapter, "shared_shell_server", False):
            from management_portal.execution.resident.shell_environment import write_shared_workspace_environment
            # Refreshed before every turn; the server's shells source it (resident_workspace_env.bash).
            write_shared_workspace_environment(environment)
    return adapter.prepare(invocation)
