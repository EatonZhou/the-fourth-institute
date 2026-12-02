"""Antigravity runtime options: permission presets and its native slash commands."""
from management_portal.execution.providers import antigravity_accounts as accounts
from ...native.options import NativeOptions


class AntigravityOptions(NativeOptions):
    permission_labels = {"portal-tools-only": "Portal tools only", "full-access": "Full Access"}
    shared_shell_server = True
    default_permission_preset = "full-access"

    def reconcile(self, definition, route, settings):
        # An empty selection follows this ACP session. A saved ID is user intent.
        return {**settings, "model": settings.get("model") or "", "reasoning_effort": ""}

    def validate_updates(self, definition, route, current, updates):
        self.validate_requested_fields(definition, updates)
        if updates.get("model"):
            definition.validate_settings(route, updates["model"])
        return dict(updates)

    def prepare_session_reset(self, read_binding, route, settings, *, cwd=None):
        from . import cli as antigravity_cli

        native_tools = self.native_options({}, settings)["native_tools_enabled"]
        binding = read_binding()
        if not binding or binding.get("provider") != "antigravity":
            return {}
        session_id = binding["backend_session_id"]
        row = accounts.account_for_route(route or binding["backend_route_id"])
        if row["route_id"] != binding["backend_route_id"]:
            raise ValueError("Antigravity account changed during session migration")
        account_id = row["account_id"]
        if not antigravity_cli.needs_new_session(
                accounts.account_home("antigravity", account_id),
                accounts.account_runtime("antigravity", account_id), session_id, not native_tools, cwd=cwd):
            return {}
        return {"session_id": session_id, "route": row["route_id"]}

    def handle_native_command(self, content, settings, *, account_route, can_update_runtime, actor, updated_at, **context):
        from ...slash_commands import _result, model_selection_settings

        parts = str(content or "").strip().split(maxsplit=1)
        action = parts[0].lower() if parts else ""
        if action == "/plan":
            from ..session_features import session_features_enabled
            if not session_features_enabled("antigravity"):
                return None
            if not can_update_runtime:
                return _result(settings, "需要会话设置权限。", title="Antigravity Plan")
            arg = parts[1].lower() if len(parts) > 1 else ""
            mode = {"on": "plan", "off": "default", "": "default" if settings.get("collaboration_mode") == "plan" else "plan"}.get(arg)
            if not mode:
                return _result(settings, "用法：/plan [on|off]", title="Antigravity Plan")
            updated = model_selection_settings(settings, {"collaboration_mode": mode}, actor=actor, updated_at=updated_at)
            return _result(updated, f"下一轮模式：{mode}", title="Antigravity Plan", updates=updated)
        if action == "/swarm":
            return _result(settings, "当前 Portal 使用的 Antigravity ACP 未提供原生 Swarm。可在 Antigravity App 或 CLI 中使用 `/swarm`。",
                           title="Antigravity Swarm")
        if action != "/orchestrator":
            return None
        observed = accounts.catalog(account_route())
        labels = observed.get("model_labels", {})
        variants = {}
        for model in observed.get("models", ()):
            label = labels.get(model, "")
            name = label.strip().casefold()
            if model == "gemini-pro-orchestrator" or name == "orchestrator" or name.startswith("orchestrator ("):
                variants[model] = label or model
        title = "Antigravity Orchestrator"
        if not variants:
            return _result(settings, "当前账号的 ACP 模型列表未提供 Orchestrator。", title=title)
        selected = parts[1] if len(parts) > 1 else ""
        if not selected and len(variants) == 1:
            selected = next(iter(variants))
        if selected not in variants:
            options = "\n".join(f"- {label} · `/orchestrator {model}`" for model, label in variants.items())
            return _result(settings, "请选择该账号提供的 Orchestrator 模型。\n\n" + options, title=title)
        if not can_update_runtime:
            return _result(settings, "当前用户不能修改这个会话的模型。", title=title)
        updated = model_selection_settings(settings, {"model": selected}, actor=actor, updated_at=updated_at)
        return _result(updated, f"已选择 `{variants[selected]}`。下一轮使用该模型。", title=title, updates=updated)

    def native_options(self, options, settings):
        preset = settings.get("permission_preset")
        sandbox = settings.get("sandbox") or ""
        custom_permissions = any(settings.get(field) for field in (
            "permissions", "approval_policy", "approvals_reviewer", "profile",
        ))
        if not preset and not custom_permissions and sandbox in {"", "danger-full-access"}:
            # The settings store can express the Provider default as an empty
            # string. Unmapped custom permission settings still fail closed.
            preset = self.default_permission_preset
        # Full Access opens the widest ACP roots (antigravity_workspace); Portal does not narrow it to the bindings.
        return {**options, "collaboration_mode": settings.get("collaboration_mode") or "default",
                "native_tools_enabled": preset == "full-access", "full_access": preset == "full-access"}
