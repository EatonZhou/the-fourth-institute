"""Resident domain responsibilities: restart."""
from __future__ import annotations

from management_common.terminal_status import TERMINAL_STATUSES
from management_portal.execution.accounts.selection_contract import QUOTA_SETTINGS

from .restart_handoff import can_preserve as can_preserve_restart_input

from . import backend as resident_backend, catalog as resident_catalog, conversation_stream as resident_conversation_stream, execution_domain as resident_execution_domain, execution_provider as resident_execution_provider, execution_work as resident_execution_work, input_queue_domain as resident_input_queue_domain, record_domain as resident_record_domain, runtime_domain as resident_runtime_domain, session_backend_domain as resident_session_backend_domain, state as resident_state
from ..domain_ports import execution_port
from .access import manage_refusal
from . import automatic_models
from .default_backend import require_account_route, selection_options
from .intake_reason import should_switch_closed_account
from .lifecycle import LifecycleStepPending
from management_common.actor_identity import canonical_actor_id
from management_portal.execution.accounts.accounts import resolve_account_configuration, runtime_configuration_catalog
from management_portal.execution.contracts import ExecutionRequest
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from dataclasses import dataclass
from typing import Any, Mapping
import copy
import hashlib
import json
import logging
import secrets
import time

from . import domain_common as resident_domain_common, session_preservation as preservation
from . import session_credits as resident_session_credits, fork_context as resident_fork_context

LOGGER = logging.getLogger(__name__)
SESSION_RESTART_STRATEGIES = frozenset({"preserve"})
SESSION_RESTART_ACTIVE_EXECUTION_POLICIES = frozenset({"wait", "cancel"})
# Runtime settings a restart request may choose for the target session.
SESSION_RESTART_SETTING_FIELDS = (
    "model", "reasoning_effort", "collaboration_mode", "service_tier", "permission_preset",
    "prompt_context", "backend_options", "account_selection",
)


@dataclass(frozen=True)
class _RestartTarget:
    """The Provider and account route a restart moves the Resident's session to, from its current ones."""

    source_provider: str
    source_route: str
    provider: str
    route: str
    definition: Any
    account: dict[str, Any]

    @property
    def same_route(self) -> bool:
        return self.source_provider == self.provider and self.source_route == self.route


@dataclass(frozen=True)
class _ActiveWork:
    """What a restart does with the Resident's active work before it replaces the session."""

    record: dict[str, Any]
    reassigned_execution_id: str = ""
    preserved_execution_id: str = ""
    preserved_message_id: str = ""
    # The restart waits for the running turn to end (resident_deferred_restart).
    scheduled: dict[str, Any] | None = None


@dataclass(frozen=True)
class _SessionRestart:
    """One admitted RestartSession: what it replaces, where it goes and how context moves there."""

    resident_id: str
    target_resident_id: str
    actor_id: str
    body: dict[str, Any]
    portal_reason: str
    intake_transition_id: str
    request_id: str
    public_request_id: str
    restart_id: str
    deferred: dict[str, Any]
    operation: str
    intent: dict[str, Any]
    source: dict[str, Any]
    target: _RestartTarget
    target_runtime_settings: dict[str, Any]
    source_binding: dict[str, Any]
    source_configuration: Any
    failed_input: dict[str, Any]
    work: _ActiveWork


def _session_restart_provider(value: object) -> str:
    key = str(value or "").strip().lower()
    if key == "provider_api":
        return key
    provider = AGENT_PROVIDERS.get(key)
    if provider is None:
        raise ValueError("Unknown target Agent provider")
    return provider.provider


def _session_restart_source(record: dict[str, Any], binding: Mapping[str, Any]) -> dict[str, Any]:
    has_session = bool(resident_backend.session_id(binding.get("backend_session_id")))
    provider, account = resident_backend.resident_account_key(record, binding)
    return {
        "provider": provider, "account_id": account,
        "has_session": has_session,
        "binding_status": "current" if has_session else "unbound",
        "backend_session_id": resident_backend.session_id(binding.get("backend_session_id")) if has_session else "",
        "provider_session_ref": str(binding.get("provider_session_ref") or "") if has_session else "",
        "generation": hashlib.sha256(json.dumps([
            provider, account, binding.get("provider_session_ref"), binding.get("backend_session_id"),
        ], ensure_ascii=False).encode()).hexdigest(),
    }


# How long a new RestartSession waits for the unfinished restart it replaces to be cancelled.
SESSION_RESTART_SUPERSEDE_SECONDS = 180.0


class _SessionRestartSuperseded(Exception):
    """An unfinished restart with other parameters is replaced by the new one."""

    def __init__(self, previous: Mapping[str, Any]) -> None:
        super().__init__("session restart superseded")
        self.previous = dict(previous)


def _pending_session_restart(record: dict[str, Any], intent: dict[str, Any]) -> dict[str, Any] | None:
    if not resident_record_domain.lifecycle_operations().pending(resident_domain_common.record_resident_id(record)):
        return None
    previous = record.get("session_restart") or {}
    if previous.get("status") == "accepted" and previous.get("intent") == intent:
        return copy.deepcopy(previous)
    if previous.get("status") in {"accepted", "cancelling"} and previous.get("restart_id"):
        # decision_d19b9909a674: a new restart replaces an unfinished one.
        raise _SessionRestartSuperseded(previous)
    source = previous.get("source") or {}
    target = previous.get("target") or {}
    route = f"{source.get('account_id') or source.get('provider') or '当前 Session'} → {target.get('account_id') or target.get('provider') or '新 Session'}"
    raise resident_domain_common.ResidentSessionConflictError(
        f"Resident 生命周期操作正在完成：{route}。本次新迁移未执行，请查看当前进度。",
        code="resident.session_restart_in_progress", restart=previous,
    )


def _admitted_session_restart(record: dict[str, Any], intent: dict[str, Any]) -> dict[str, Any] | None:
    """Re-check under the Resident lock: a restart admitted meanwhile by someone else is a conflict here."""
    try:
        return _pending_session_restart(record, intent)
    except _SessionRestartSuperseded as superseded:
        raise resident_domain_common.ResidentSessionConflictError(
            "另一次 Session 重启刚刚开始，本次重启未执行，请查看当前进度后重试。",
            code="resident.session_restart_in_progress", restart=superseded.previous,
        ) from None


def _record_session_restart_phase(resident_id: str, restart_id: str, phase: str) -> None:
    with resident_record_domain.state_lock(resident_id):
        current = resident_record_domain.find_resident(resident_id)
        state = (current or {}).get("session_restart") or {}
        if state.get("restart_id") != restart_id or state.get("status") != "accepted" or state.get("phase") == phase:
            return
        now = resident_domain_common.now_iso()
        current["session_restart"] = {**state, "phase": phase, "phase_started_at": now}
        current["updated_at"] = now
        resident_record_domain.save_resident_record(current)


def _apply_resident_session_target(
    record: dict[str, Any],
    provider: str,
    route: str,
    *,
    runtime_settings: Mapping[str, Any] | None = None,
) -> None:
    from .settings_contract import stage_runtime_settings
    definition = AGENT_PROVIDERS.get(provider)
    if (record.get("backend"), record.get("backend_route_id")) != (provider, route):
        resident_record_domain.clear_threshold_release(record)
    record["backend"] = provider
    record["backend_route_id"] = route
    settings = dict(runtime_settings or (definition.runtime_adapter().defaults(definition, {}) if definition else {}))
    # The provider and its configuration change in the same Resident commit.
    # A prepared candidate must not mutate the still-active provider settings.
    stage_runtime_settings(record, settings)


def get_resident_runtime_route(resident_id: str, actor: str = "") -> dict[str, Any]:

    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    account = resident_backend.execution_account(target.record)
    return {
        "backend": resident_backend.execution_backend(target.record),
        "account_id": str(account.get("account_id") or ""),
    }


def get_resident_automatic_catalog(resident_id: str, actor: str, provider: str) -> dict[str, Any]:
    from .access import can_manage
    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor, require_visible=True)
    if not can_manage(target.record, canonical_actor_id(actor)):
        raise manage_refusal(target.record)
    return automatic_models.catalog(target.resident_id, provider)


def get_resident_restart_options(
    resident_id: str,
    actor: str = "",
) -> dict[str, Any]:
    from . import access as resident_access, initialization as resident_initialization
    from management_portal.execution.accounts.backends import offered
    target = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor,
        require_visible=True,
    )
    actor_id = canonical_actor_id(actor)
    record = target.record
    if not resident_access.can_manage(record, actor_id):
        raise manage_refusal(record)
    source = resident_backend.session_record(record)
    source_snapshot = _session_restart_source(record, source)
    has_context = source_snapshot["has_session"] or _unbound_previous_context(record, source_snapshot)
    catalog = offered(target.resident_id, runtime_configuration_catalog())["backends"]
    return {
        "resident_id": target.resident_id,
        "source": source_snapshot,
        "initialization": resident_initialization.view(target.resident_id, actor_id)
        if resident_initialization.blocked(record) else {},
        "restart": _current_restart_view(record, source),
        "runtime_settings": resident_runtime_domain.read_resident_runtime_settings(record),
        "choose_runtime_settings": True,
        "credits_confirmation": {"allowed": resident_session_credits.human_actor(actor_id),
                                 "scope": "target_session"},
        "preservation_capabilities": preservation.preservation_capabilities(),
        "providers": [{"id": row["provider"], "label": row.get("label", row["provider"]),
                       "recommended_route": row.get("recommended_route"),
                       "operations": row.get("operations", []), "account_selection": row.get("account_selection", {})} for row in catalog],
        "accounts": {row["provider"]: [{"id": route["backend_route_id"], "account_id": route.get("account_id", ""), "label": route["label"],
                                      "context_options": preservation.context_options(source_snapshot, row["provider"], route["backend_route_id"], has_context=has_context)} for route in row["routes"]]
                     for row in catalog},
        "strategies": preservation.context_options(source_snapshot, "", "", has_context=has_context),
        "active_job_policies": ["wait", "cancel"],
    }


def _current_restart_view(record: Mapping[str, Any], binding: Mapping[str, Any]) -> dict[str, Any]:
    """Project consumption without rewriting the immutable selection receipt."""
    view = copy.deepcopy(record.get("session_restart") or {})
    if view.get("operation") == "clear_context":
        view.pop("context_before_clear", None)
        if view.get("status") == "completed":
            view["cleanup_pending"] = resident_record_domain.lifecycle_operations().pending(
                resident_domain_common.record_resident_id(record), operation_id=view.get("cleanup_operation_id", ""),
            )
        return view
    if view.get("context_strategy") == "preserve" and view.get("context_result") == "pending_first_input":
        if view.get("context_reset_at", "") != str(record.get("context_reset_at") or ""):
            view.update(context_result="discarded", handoff_state="discarded")
        elif binding and execution_port.sessions().has_context(
            resident_backend.execution_binding_id(record), agent_id=resident_domain_common.record_resident_id(record),
        ):
            view.update(context_result="delivered", handoff_state="delivered")
        else:
            view["handoff_state"] = "pending"
        return view
    pending = view.get("pending_handoff")
    if not isinstance(pending, Mapping) or view.get("context_result") != "pending_first_input":
        return view
    view["configuration_context_result"] = view["context_result"]
    if ("context_reset_at" in pending
            and pending["context_reset_at"] != str(record.get("context_reset_at") or "")):
        view.update(context_result="discarded", handoff_state="discarded")
        return view
    from . import pending_session_context as resident_pending_session_context
    try:
        # Validate operation, target, reset boundary and actual binding before
        # attributing any acceptance. A merely created session is not enough.
        resident_pending_session_context.validate_handoff(record)
        accepted = bool(binding) and execution_port.sessions().has_context(
            resident_backend.execution_binding_id(record),
            agent_id=resident_domain_common.record_resident_id(record),
        )
    except (ValueError, KeyError, RuntimeError, OSError):
        view["handoff_state"] = "unknown"
        return view
    view["handoff_state"] = "delivered" if accepted else "pending"
    if accepted:
        view["context_result"] = "delivered"
    return view


def get_resident_session_restart(
    resident_id: str,
    actor: str = "",
) -> dict[str, Any]:
    """Return the narrow authoritative migration snapshot for HATG readers."""

    target = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor,
        require_visible=True,
    )
    binding = resident_backend.session_record(target.record)
    return {
        "resident_id": target.resident_id,
        "source": _session_restart_source(
            target.record,
            binding,
        ),
        "restart": _current_restart_view(target.record, binding),
        "actual_binding": binding,
    }


def restart_resident_session(
    resident_id: str,
    actor: str,
    payload: object,
    *,
    portal_reason: str = "",
    intake_transition_id: str = "",
) -> dict[str, Any]:
    """Select an unbound Provider/account or admit a durable session replacement.

    ``portal_reason`` preserves the origin when a previously admitted restart
    resumes. Ordinary inputs do not trigger session replacement for tool metadata.
    """
    from . import access as resident_access

    body = payload if isinstance(payload, dict) else {}
    operation, requested_strategy = _requested_restart(body)
    actor_id = canonical_actor_id(actor)
    if body.get("credits_consent") is not None and not resident_session_credits.human_actor(actor_id):
        raise PermissionError("只有已登录的人类可以确认本次 Session 使用 credits")
    if not actor_id:
        raise ValueError("需要登录后重启 session")
    target = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor_id,
        require_visible=True,
    )
    record = target.record
    if not portal_reason and not resident_access.can_manage(record, actor_id):
        raise manage_refusal(record)
    if resident_backend.execution_backend(record) != "provider_api" and not resident_execution_provider.provider_for(
        record
    ).capabilities.supports_session_restart:
        raise ValueError("该 Resident ExecutionProvider 没有可重启 session")
    request_id = str(body.get("idempotency_key") or "")
    with resident_record_domain.state_lock(resident_id):
        record = copy.deepcopy(resident_record_domain.find_resident(resident_id) or record)
        if not portal_reason and not resident_access.can_manage(record, actor_id):
            raise manage_refusal(record)
        if portal_reason == "quota_switch" and intake_transition_id:
            if record.get("intake_transition_id") != intake_transition_id or not should_switch_closed_account(record):
                return {"status": "superseded"}
            previous = record.get("session_restart") or {}
            if previous.get("request_id") == request_id or previous.get("status") == "accepted":
                return previous
        previous_restart = record.get("session_restart") or {}
        from .deferred_restart import pending as deferred_restart, release_finished
        deferred = deferred_restart(record)
        if release_finished(record, deferred):
            deferred = {}
        replayed = _replayed_restart(previous_restart, deferred, request_id, body)
        if replayed is not None:
            return replayed
        admitted_strategy = _admitted_restart_strategy(previous_restart, deferred, body, actor_id)
        source_binding = resident_backend.session_record(record)
        source_configuration = preservation.configuration_version(record)
    source = _session_restart_source(record, source_binding)
    auto_recover = body.get("auto_recover_account") is True
    if auto_recover and not admitted_strategy:
        from .account_policy import migration_target_options, resident_account
        from ..family.low_quota import preferred_account
        accounts = execution_port.service().accounts()["accounts"]
        source_account = resident_account(record, accounts)
        quota_closed = record.get("intake_open") is False and str(record.get("intake_transition_id") or "").startswith("quota:")
        retiring = body.get("retiring_account_id")
        if retiring and source_account.get("account_id") != retiring:
            raise ValueError("Resident 使用的账号已更改，请刷新删除计划")
        if not source_account or (not retiring and
            source_account.get("enabled") is not False
            and source_account.get("login_state") not in {"login_expired", "logged_out"}
            and not quota_closed
        ):
            raise ValueError("当前账号没有已确认的阻塞，请刷新状态")
        settings = record.get("execution_settings") or {}
        candidate = preferred_account(settings, source_account, accounts, principal=resident_id,
                                      catalog_reader=automatic_models.migration_catalog)
        if not candidate:
            raise ValueError("没有符合权限、模型和额度要求的账号可自动迁移，请手动选择")
        body = {**body, **migration_target_options(
            candidate, source["provider"], source_settings=settings, source_account=source_account,
        )}
    source_provider, target_provider = _restart_providers(body, source)
    if requested_strategy not in SESSION_RESTART_STRATEGIES and not admitted_strategy:
        raise ValueError("账号切换使用 preserve，保留完整有效上下文")
    active_execution_policy = str(body.get("active_execution_policy") or "wait").strip().lower()
    if active_execution_policy not in SESSION_RESTART_ACTIVE_EXECUTION_POLICIES:
        raise ValueError("active_execution_policy 必须是 wait 或 cancel")
    restart_target = _restart_target(body, source, source_provider, target_provider, resident_id=resident_id)
    if operation == "switch_account" and not restart_target.same_route:
        from .default_backend import BackendUseDenied, require_backend_use
        try:
            require_backend_use(record, restart_target.provider, restart_target.route)
        except BackendUseDenied as error:
            raise PermissionError("此 Resident 没有目标账号的使用权，请手动选择") from error
    if body.get("credits_consent"):
        raise ValueError("切换仅保存配置；请在首次真实输入的额度提示中授权 credits")
    if operation == "switch_account" and restart_target.same_route and not admitted_strategy:
        if any(key in body for key in SESSION_RESTART_SETTING_FIELDS):
            raise ValueError("同账号参数修改请使用 UpdateResidentSettings；无需记忆交接或重建会话")
        return _unchanged_restart(resident_id, operation, source_binding)
    target_runtime_settings = _target_runtime_settings(record, body, restart_target, actor_id)
    if body.get("target_account") and not portal_reason and not auto_recover:
        target_runtime_settings["account_selection"] = "fixed"
    intent = _restart_intent(body, operation, source, restart_target, active_execution_policy)
    failed_input = _failed_input_for_opt_out(record, body)
    pending = _pending_restart(resident_id, actor_id, record, intent)
    if pending:
        return pending
    work = _settle_active_work(
        record, target.resident_id, actor_id, body, source, restart_target, intent,
        active_execution_policy=active_execution_policy, portal_reason=portal_reason,
    )
    if work.scheduled is not None:
        return work.scheduled
    restart = _SessionRestart(
        resident_id=resident_id,
        target_resident_id=target.resident_id,
        actor_id=actor_id,
        body=body,
        portal_reason=portal_reason,
        intake_transition_id=intake_transition_id,
        request_id=request_id,
        # A deferred request advances the same operation, including after a lost
        # handoff response. Its public identity must not become a second restart.
        public_request_id=str(deferred['request_id']) if deferred else request_id,
        restart_id=str(previous_restart['restart_id']) if deferred else f"restart_{secrets.token_hex(12)}",
        deferred=deferred,
        operation=operation,
        intent=intent,
        source=source,
        target=restart_target,
        target_runtime_settings=target_runtime_settings,
        source_binding=source_binding,
        source_configuration=source_configuration,
        failed_input=failed_input,
        work=work,
    )
    return _configure_session_target(restart)


def _requested_restart(body: Mapping[str, Any]) -> tuple[str, str]:
    """The requested operation and context strategy, checked against each other."""

    operation = str(body.get("operation") or "restart")
    if operation not in {"switch_account", "restart"}:
        raise ValueError("operation 必须是 switch_account 或 restart")
    requested_strategy = str(body.get("context_strategy") or "preserve").strip().lower()
    if body.get("resume_failed_input"):
        raise ValueError("切换不重派失败输入；请对具体输入单独重试")
    return operation, requested_strategy


def _replayed_restart(
    previous_restart: Mapping[str, Any], deferred: Mapping[str, Any], request_id: str, body: Mapping[str, Any],
) -> dict[str, Any] | None:
    """The restart a repeated request already started; None for a new request."""

    if request_id and deferred.get("request_id") == request_id:
        preservation.check_replay(previous_restart, body)
        return copy.deepcopy(previous_restart)
    if deferred and request_id != (deferred.get("payload") or {}).get("idempotency_key"):
        raise ValueError("已有等待本轮结束的迁移，请先取消原迁移")
    if request_id and previous_restart.get("request_id") == request_id:
        preservation.check_replay(previous_restart, body)
        return copy.deepcopy(previous_restart)
    return None


def _admitted_restart_strategy(previous: Mapping[str, Any], deferred: Mapping[str, Any],
                               body: Mapping[str, Any], actor_id: str) -> str:
    """Honor an already admitted intent, never a caller-supplied legacy flag."""
    if not deferred:
        return ""
    if body != deferred.get("payload") or actor_id != canonical_actor_id(deferred.get("actor")):
        raise ValueError("延迟迁移必须沿原提交者与原请求继续")
    strategy = str((previous.get("intent") or {}).get("context_strategy") or "")
    return "preserve" if strategy in {"preserve", "native", "local"} else ""


def _restart_providers(body: Mapping[str, Any], source: Mapping[str, Any]) -> tuple[str, str]:
    source_provider = _session_restart_provider(source["provider"])
    target_provider = _session_restart_provider(
        body.get("target_provider") or source_provider
    )
    if source_provider != target_provider and (
        not isinstance(body.get("model"), str) or not body["model"].strip()
    ):
        raise ValueError("跨 Provider 切换必须明确指定目标 model")
    return source_provider, target_provider


def _restart_target(
    body: Mapping[str, Any], source: Mapping[str, Any], source_provider: str, target_provider: str,
    *, resident_id: str = "",
) -> _RestartTarget:
    source_route = source["account_id"]
    from management_portal.execution.accounts.selection_contract import mode
    automatic = "account_selection" in body and mode(body["account_selection"]) == "auto"
    if automatic and (body.get("target_account") or target_provider == "provider_api"):
        raise ValueError("按额度自动选择仅适用于原生后端，且不能同时指定固定账号")
    requested_route = str(body.get("target_account") or "").strip()
    if automatic and resident_id:
        requested_route = automatic_models.route(resident_id, target_provider, body)
    inherit = not automatic and not requested_route and source_provider == target_provider
    if inherit:
        requested_route = source_route
    if target_provider == "provider_api":
        if not requested_route:
            raise ValueError("请选择 Model API 账号")
        selected_account = resolve_account_configuration(requested_route, "")
    else:
        # An ordinary restart carries the existing identity. An empty route
        # must not silently turn that request into a new account selection.
        if inherit or body.get("account_selection") == "fixed":
            require_account_route(target_provider, requested_route)
        if inherit and source.get("has_session"):
            selected_account = resolve_account_configuration(target_provider, requested_route, bound=True)
        elif requested_route:
            selected_account = resolve_account_configuration(target_provider, requested_route)
        else:
            selected_account = resolve_account_configuration(
                target_provider, "", runtime_options=selection_options(body),
            )
    return _RestartTarget(
        source_provider=source_provider,
        source_route=source_route,
        provider=target_provider,
        route=requested_route if target_provider == "provider_api" else str(selected_account.get("backend_route_id") or ""),
        definition=AGENT_PROVIDERS.get(target_provider),
        account=selected_account,
    )


def _unchanged_restart(resident_id: str, operation: str, source_binding: Mapping[str, Any]) -> dict[str, Any]:
    return {"status": "completed", "phase": "unchanged", "no_op": True,
            "operation": operation, "operation_id": "", "restart_id": "", "resident_id": resident_id,
            "context_strategy": "preserve", "context_result": "unchanged",
            "actual_binding": copy.deepcopy(source_binding), "model_operation": False}


def _target_runtime_settings(
    record: dict[str, Any], body: Mapping[str, Any], target: _RestartTarget, actor_id: str,
) -> dict[str, Any]:
    """The runtime settings the Resident has on the target: its current ones reconciled with the request."""

    definition, target_provider, target_route = target.definition, target.provider, target.route
    current_settings = resident_runtime_domain.read_resident_runtime_settings(record)
    if target.source_provider != target_provider:
        # Portal intent survives Provider changes. Provider model/transport
        # parameters are reconciled independently against the destination.
        current_settings = {key: copy.deepcopy(current_settings[key]) for key in (
            "auto_merge", "auto_inject",
            "capability_config", "prompt_injection", "agent_harness", "prompt_context", "allow_subagents", "allow_request_permission", *QUOTA_SETTINGS,
        ) if key in current_settings}
        if target_provider != "provider_api":
            current_settings.pop("prompt_context", None)
    native_fields = ("collaboration_mode", "service_tier", "permission_preset")
    native_updates = {key: body[key] for key in native_fields if key in body}
    if target_provider == "provider_api":
        from management_portal.execution.resident.configuration import API_RUNTIME_SETTINGS
        if native_updates:
            raise ValueError("Model API 不支持原生会话的 Mode、Speed 或 Permissions")
        if body.get("reasoning_effort"):
            raise ValueError("Model API 推理参数应放在 backend_options.parameters 中")
        settings = {key: value for key, value in current_settings.items()
                    if key in {*API_RUNTIME_SETTINGS, "capability_config", "allow_subagents", "allow_request_permission", *QUOTA_SETTINGS, "auto_merge", "auto_inject"}}
        settings.update({key: body[key] for key in ("model", "prompt_context", "backend_options") if key in body})
        target_runtime_settings = resident_runtime_domain.resident_runtime_settings_from_register_payload(
            {**record, "backend": target_provider, "backend_route_id": target_route},
            {"runtime_settings": settings}, actor_id, resident_domain_common.now_iso(),
        )
    else:
        if "prompt_context" in body or "backend_options" in body:
            raise ValueError("迁移中的 prompt_context/backend_options 仅适用于 Model API")
        target_runtime_settings = definition.runtime_adapter().reconcile(definition, target_route, current_settings)
        from management_portal.execution.resident.configuration import normalize_configuration_settings
        target_runtime_settings.update(normalize_configuration_settings(target_runtime_settings, target_provider))
    if definition and (body.get("model") or body.get("reasoning_effort")):
        model, effort = definition.validate_settings(target_route,
            str(body.get("model") or target_runtime_settings.get("model") or ""),
            str(body.get("reasoning_effort") or ""))
        requested_settings = {**target_runtime_settings, "model": model}
        if "reasoning_effort" in body:
            requested_settings["reasoning_effort"] = effort
        target_runtime_settings = definition.runtime_adapter().reconcile(definition, target_route, requested_settings)
    if definition and native_updates:
        checked = definition.runtime_adapter().validate_updates(definition, target_route, target_runtime_settings, native_updates)
        target_runtime_settings = definition.runtime_adapter().reconcile(definition, target_route, {**target_runtime_settings, **checked})
    if definition:
        from management_portal.execution.resident.configuration import require_selected_options
        require_selected_options({**current_settings, **body}, target_runtime_settings)
    if definition and "account_selection" in body:
        from management_portal.execution.accounts.selection_contract import mode
        target_runtime_settings["account_selection"] = mode(body["account_selection"])
    return target_runtime_settings


def _unbound_previous_context(record: Mapping[str, Any], source: Mapping[str, Any]) -> bool:
    # A failed input can leave history before the Provider session was bound.
    # Cleared context never makes an old session eligible for handoff again.
    return source["provider"] == "provider_api" or (not source["has_session"] and bool(
        execution_port.latest_provider_session_ref(
            record["resident_id"], since=str(record.get("context_reset_at") or ""),
        )
    ))


def _restart_intent(
    body: Mapping[str, Any],
    operation: str,
    source: Mapping[str, Any],
    target: _RestartTarget,
    active_execution_policy: str,
) -> dict[str, Any]:
    """What the restart asks for; an unfinished restart with the same intent is the same restart."""

    intent = {
        "operation": operation,
        "source_generation": source["generation"], "target_provider": target.provider,
        "target_account": target.route, "context_strategy": "preserve", "active_execution_policy": active_execution_policy,
        "resume_failed_input": body.get("resume_failed_input", False),
        **({"credits_consent": copy.deepcopy(body["credits_consent"])} if body.get("credits_consent") else {}),
        **({"runtime_settings": {key: body[key] for key in SESSION_RESTART_SETTING_FIELDS if key in body}}
           if any(key in body for key in SESSION_RESTART_SETTING_FIELDS) else {}),
    }
    if not isinstance(intent["resume_failed_input"], bool):
        raise ValueError("resume_failed_input 必须是 boolean")
    return intent


def _failed_input_for_opt_out(
    record: dict[str, Any], body: Mapping[str, Any],
) -> dict[str, Any]:
    from .work_recovery import latest_failed_input
    # An explicit opt-out must also suppress an older automatic recovery choice.
    # An omitted choice keeps the default non-retry path free of unrelated inputs.
    if body.get("resume_failed_input") is False:
        return latest_failed_input(record)
    return {}


def _pending_restart(
    resident_id: str, actor_id: str, record: dict[str, Any], intent: dict[str, Any],
) -> dict[str, Any] | None:
    """The unfinished restart with this intent, after cancelling one with another intent."""

    try:
        with resident_record_domain.state_lock(resident_id):
            return _pending_session_restart(resident_record_domain.find_resident(resident_id) or record, intent)
    except _SessionRestartSuperseded as superseded:
        _supersede_session_restart(resident_id, actor_id, superseded.previous)
        with resident_record_domain.state_lock(resident_id):
            return _admitted_session_restart(resident_record_domain.find_resident(resident_id) or record, intent)


def _settle_active_work(
    record: dict[str, Any],
    resident_id: str,
    actor_id: str,
    body: dict[str, Any],
    source: dict[str, Any],
    target: _RestartTarget,
    intent: dict[str, Any],
    *,
    active_execution_policy: str,
    portal_reason: str,
) -> _ActiveWork:
    """Keep, move, wait for or cancel the active work, as the restart's policy and the work allow."""

    current_job = resident_execution_work.read(record)
    if not current_job or not resident_execution_work.is_active(current_job):
        return _ActiveWork(record)
    if active_execution_policy == "wait" and can_preserve_restart_input(record, current_job):
        # Intake may already be closed while durable inputs wait for a new
        # session, or admission may be waiting for a safe account. Such
        # inputs have not entered Execution, so session migration
        # can preserve their message/execution identities.
        return _ActiveWork(
            record,
            preserved_execution_id=str(current_job.get("execution_id") or ""),
            preserved_message_id=str(current_job.get("user_message_id") or ""),
        )
    if active_execution_policy == "wait":
        candidate_execution_id = resident_execution_work.submitted_execution_id(current_job)
        can_preserve_queued_execution = (
            not source["has_session"]
            and target.source_provider == target.provider
            and bool(target.route)
            and bool(candidate_execution_id)
        )
        if can_preserve_queued_execution:
            outcome = execution_port.service().reassign_queued_route(
                candidate_execution_id,
                actor=resident_execution_work.request_actor(current_job),
                backend_route_id=target.route,
                performed_by=actor_id,
            )
            if outcome.get("execution_id") != candidate_execution_id:
                raise RuntimeError("Execution account reassignment receipt is missing or mismatched")
            if outcome.get("reassigned") is not False:
                return _ActiveWork(record, reassigned_execution_id=candidate_execution_id)
            if outcome.get("reason") != "not_unstarted":
                raise RuntimeError("Execution account reassignment returned an unknown outcome")
        from .deferred_restart import schedule
        return _ActiveWork(record, scheduled=schedule(
            record, actor_id, body, source, intent, portal_reason=portal_reason,
        ))
    resident_execution_domain.request_resident_execution_cancellation(
        resident_id,
        actor_id,
        str(current_job.get("user_message_id") or ""),
    )
    refreshed = resident_record_domain.resolve_resident_runtime_target(
        resident_id,
        actor_id,
        require_visible=True,
    ).record
    current_job = resident_execution_work.read(refreshed)
    if current_job and resident_execution_work.is_active(current_job):
        raise RuntimeError("当前工作正在停止，请稍后重试 session 重启")
    return _ActiveWork(refreshed)


def _is_preserved_held_job(record: dict[str, Any], job: dict[str, Any], execution_id: str, message_id: str) -> bool:
    """Whether ``job`` is still the held input a restart keeps across the session switch."""

    return bool(
        execution_id
        and resident_execution_work.is_active(job)
        and can_preserve_restart_input(record, job)
        and str(job.get("execution_id") or "") == execution_id
        and str(job.get("user_message_id") or "") == message_id
    )


def _check_unchanged_since_admission(
    current: dict[str, Any], restart: _SessionRestart, *, reassigned_execution_id: str = "",
) -> None:
    """Under the Resident lock: the configuration, session and work the restart was admitted for still stand."""

    from .deferred_restart import waiting_to_clear
    if waiting_to_clear(current):
        raise ValueError("已有等待本轮结束的上下文清空")
    current_binding = resident_backend.session_record(current, expected_binding=restart.source_binding)
    if preservation.configuration_version(current) != restart.source_configuration:
        raise ValueError("Resident configuration changed before session preparation")
    if bool(current_binding) != bool(restart.source_binding):
        raise ValueError("当前 Session 已变化，请刷新后重试")
    active_now = resident_execution_work.read(current)
    same_held_job = _is_preserved_held_job(
        current, active_now, restart.work.preserved_execution_id, restart.work.preserved_message_id,
    )
    if resident_execution_work.is_active(active_now) and (
        not same_held_job
        and (
            not reassigned_execution_id
            or resident_execution_work.submitted_execution_id(active_now) != reassigned_execution_id
        )
    ):
        raise ValueError("Resident 已开始新的工作，请稍后重试")


def _configure_session_target(restart: _SessionRestart) -> dict[str, Any]:
    """A restart that needs no prepared session only changes the Resident's Provider configuration."""

    from . import access as resident_access

    resident_id, actor_id, target = restart.resident_id, restart.actor_id, restart.target
    # A Resident can switch accounts before its first input creates a trace.
    resident_catalog.ensure_resident_agent(restart.work.record, actor=actor_id)
    resident_fork_context.require_snapshot(execution_port.agent_context_snapshot(resident_id))
    with resident_record_domain.state_lock(resident_id, transactional=False):
        current = copy.deepcopy(resident_record_domain.find_resident(resident_id) or {})
        if not current:
            raise KeyError("resident not found")
        if not restart.portal_reason and not resident_access.can_manage(current, actor_id):
            raise manage_refusal(current)
        previous = current.get("session_restart") or {}
        if restart.request_id and previous.get("request_id") == restart.request_id:
            preservation.check_replay(previous, restart.body)
            return copy.deepcopy(previous)
        pending = _admitted_session_restart(current, restart.intent)
        if pending:
            return pending
        _check_unchanged_since_admission(current, restart, reassigned_execution_id=restart.work.reassigned_execution_id)
        previous_settings = resident_runtime_domain.read_resident_runtime_settings(current)
        _apply_resident_session_target(
            current,
            target.provider,
            target.route,
            runtime_settings=restart.target_runtime_settings,
        )
        current["session_state"] = "pending_create"
        state = _configured_restart_state(restart)
        # Initialization on the old binding cannot mark the new one seeded.
        for key in ("context_compaction_policy", "context_compaction_state", "context_compacted_at"):
            current.pop(key, None)
        current["session_restart"] = state
        current["updated_at"] = state["configured_at"]
        replacement = None
        try:
            if restart.source_binding:
                replacement = _detach_previous_session(current, restart.source_binding)
            resident_catalog.get_catalog().state_store.transaction(
                lambda: _commit_session_configuration(current, restart, previous_settings)
            )
        except Exception:
            if replacement is not None:
                resident_backend.restore_replaced_session(restart.work.record, replacement)
            raise
    if restart.intake_transition_id:
        resident_execution_domain.resume_resident_execution(resident_id)
    elif not target.same_route and current.get("intake_open") is False:
        from ..domain_ports import resident_domain_port
        resident_domain_port.recheck_quota_closed_intake(current, account_switched=True)
    return copy.deepcopy(state)


def _configured_restart_state(restart: _SessionRestart) -> dict[str, Any]:
    target = restart.target
    reassigned_execution_id = restart.work.reassigned_execution_id
    state = {
        "operation": restart.operation, "operation_id": restart.restart_id,
        "request_signature": preservation.request_signature(restart.body),
        "context_result": "pending_first_input",
        "context_reset_at": str(restart.work.record.get("context_reset_at") or ""),
        "model_operation": False,
        "status": "completed", "phase": "completed", "configuration_only": True,
        "restart_id": restart.restart_id, "request_id": restart.public_request_id,
        "resident_id": restart.target_resident_id,
        "source": {"provider": target.source_provider, "account_id": target.source_route},
        "target": {"provider": target.provider, "account_id": target.route},
        "provider": target.provider, "account_id": target.route,
        "previous_session_retained": restart.source["has_session"],
        "context_strategy": restart.intent["context_strategy"],
        "active_execution_reassigned": bool(reassigned_execution_id),
        "execution_id": reassigned_execution_id,
        "configured_by": restart.actor_id, "configured_at": resident_domain_common.now_iso(),
        "resume_message_id": "",
        "resume_failed_input": restart.intent["resume_failed_input"],
        "failed_message_id": str(restart.failed_input.get("message_id") or ""),
    }
    if restart.portal_reason:
        state["reason"] = restart.portal_reason
    if restart.deferred:
        state["deferred"] = copy.deepcopy(restart.deferred)
        state["execution_request_id"] = restart.request_id
    return state


def _detach_previous_session(current: dict[str, Any], source_binding: dict[str, Any]) -> dict[str, Any] | None:
    """Release the session a configuration-only restart leaves behind; its paused goal stays paused.

    Returns the replacement to restore when the configuration commit fails.
    """

    replacement = None
    if source_binding:
        resident_backend.delete_session_identity(current, expected_provider_session_ref=str(source_binding.get("provider_session_ref") or ""))
        replacement = {"previous_binding": source_binding, "current_binding": {
            "binding_id": resident_backend.execution_binding_id(current), "provider_session_ref": "", "detached": True}}
    native_goal = current.get("codex_goal")
    if isinstance(native_goal, dict) and native_goal.get("status") == "active":
        current["codex_goal"] = {**native_goal, "status": "paused", "paused_reason": "session_restart"}
    return replacement


def _commit_session_configuration(current: dict[str, Any], restart: _SessionRestart, previous_settings) -> None:
    if restart.failed_input:
        from .work_recovery import set_recovery_entry
        set_recovery_entry(current, str(restart.failed_input["message_id"]), disabled=True)
    resident_record_domain.save_resident_record(current, commit_configuration=True)
    from .model_history import options
    if options(previous_settings) != options(restart.target_runtime_settings):
        resident_conversation_stream.get_repository().execution_settings_changed(
            current["resident_id"], restart.target_runtime_settings, previous=previous_settings,
            backend=restart.source["provider"],
        )
    if restart.intake_transition_id and current.get("intake_transition_id") == restart.intake_transition_id:
        resident_input_queue_domain.commit_resident_intake_state(current, resident_state.INTAKE_OPEN)


def resume_resident_session_restart(step: dict[str, Any]) -> None:
    resident_id, state = step["resident_id"], step["state"]
    saved = (resident_record_domain.find_resident(resident_id) or {}).get("session_restart") or {}
    if saved.get("restart_id") != state["restart_id"]:
        raise ValueError("Resident session restart identity changed")
    if saved.get("status") in TERMINAL_STATUSES:
        resident_backend.discard_prepared_session(step["prepared_binding_id"])
        return
    request = ExecutionRequest.from_payload(step["request"])
    service = execution_port.service()
    cancel_requested = saved.get("status") == "cancelling"
    if cancel_requested:
        try:
            snapshot = service.resume(
                request.execution_id, actor=request.actor,
                correlation_id=request.correlation_id, service_type="agent_session", provider=request.provider,
            )
        except KeyError:
            snapshot = {"status": "cancelled", "result": {"status": "cancelled"}}
        if snapshot.get("status") not in TERMINAL_STATUSES:
            snapshot = service.cancel(
                request.execution_id,
                actor=request.actor,
                reason="resident_session_restart_cancelled",
                performed_by=str(saved.get("cancelled_by") or request.actor),
            )
    else:
        policy = step.get("quota_override")
        if policy:
            with resident_record_domain.state_lock(resident_id):
                current = resident_record_domain.find_resident(resident_id)
                restart = current.get("session_restart") or {}
                if restart.get("restart_id") != saved["restart_id"] or restart.get("status") in TERMINAL_STATUSES:
                    return
                current["credits_preparation_policy"] = policy
                resident_record_domain.save_resident_record(current, commit_configuration=True)
        try:
            snapshot = service.resume(
                request.execution_id, actor=request.actor,
                correlation_id=request.correlation_id, service_type="agent_session", provider=request.provider,
            )
        except KeyError:
            try:
                snapshot = service.submit(request)
            except (ValueError, PermissionError) as error:
                snapshot = {"status": "failed", "result": {"status": "failed", "error": str(error)}}
    if snapshot.get("status") not in TERMINAL_STATUSES:
        phase = "cancelling" if cancel_requested else "queued"
        if snapshot.get("status") in {"claimed", "running"}:
            prepared = resident_backend.session_record_for_binding(step["prepared_binding_id"])
            phase = ("initializing" if state.get("model_operation") else "importing_context") if prepared.get("backend_session_id") else "creating_session"
        else:
            reason = (snapshot.get("scheduler") or {}).get("queue_reason")
            if reason in {"capacity", "dispatch_interval", "session_binding"}:
                phase = f"waiting_{reason}"
        _record_session_restart_phase(resident_id, state["restart_id"], phase)
        raise LifecycleStepPending()
    result = snapshot.get("result") or {}
    failure = ""
    if not cancel_requested and (
        snapshot.get("status") != "completed"
        or result.get("status", "completed") != "completed"
    ):
        failure = str(resident_domain_common.ResidentExecutionFailed(snapshot, "Session initialization failed"))
    prepared_id = step["prepared_binding_id"]
    _record_session_restart_phase(resident_id, state["restart_id"], "switching" if not failure else "failed")
    prepared = resident_backend.session_record_for_binding(prepared_id)
    replacement = None
    with resident_record_domain.state_lock(resident_id, transactional=False):
        current = copy.deepcopy(resident_record_domain.find_resident(resident_id) or {})
        if (current.get("session_restart") or {}).get("restart_id") != state["restart_id"]:
            raise ValueError("Resident session restart identity changed")
        current_restart = current.get("session_restart") or {}
        cancel_requested = cancel_requested or current_restart.get("status") == "cancelling"
        target_provider, target_route = state["target"]["provider"], state["target"]["account_id"]
        same_held_job = False
        if not failure and not cancel_requested:
            try:
                if (state.get("source_configuration") and
                        preservation.configuration_version(current) != state["source_configuration"]):
                    raise ValueError("Resident configuration changed while preparing candidate session")
                active_now = resident_execution_work.read(current)
                preserved_held_input = state.get("preserved_held_input") or {}
                same_held_job = _is_preserved_held_job(
                    current, active_now,
                    str(preserved_held_input.get("execution_id") or ""),
                    str(preserved_held_input.get("message_id") or ""),
                )
                # Inputs received while this restart owns the closed intake
                # have not reached Execution. They can use the promoted
                # session, just like an unstarted input held at admission.
                if resident_execution_work.is_active(active_now) and not same_held_job:
                    raise ValueError("Resident 已开始新的工作，不能替换其 Session")
                if prepared.get("backend_session_id"):
                    replacement = resident_backend.replace_with_prepared_session(current, prepared_id, expected_binding=step["source_binding"])
                else:
                    binding = resident_backend.session_record(current)
                    if (
                        not result.get("backend_session_id")
                        or binding.get("backend_session_id") != result["backend_session_id"]
                        or binding.get("provider") != target_provider
                        or str(binding.get("backend_route_id") or "") != target_route
                    ):
                        raise RuntimeError("新 Provider session 缺少可提升的持久 binding")
                    replacement = {"previous_binding": step["source_binding"], "current_binding": binding}
            except (ValueError, RuntimeError, KeyError) as error:
                if execution_port.is_unavailable(error):
                    raise
                failure = str(error)
        if not failure and not cancel_requested:
            _apply_resident_session_target(
                current,
                target_provider,
                target_route,
                runtime_settings=(
                    state.get("target_runtime_settings")
                    if isinstance(state.get("target_runtime_settings"), dict)
                    else None
                ),
            )
            native_goal = current.get("codex_goal")
            if state["context_strategy"] == "fresh":
                current.pop("context_compaction_policy", None)
                current.pop("context_compaction_state", None)
            if isinstance(native_goal, dict) and native_goal.get("status") == "active":
                current["codex_goal"] = {**native_goal, "status": "paused", "paused_reason": "session_restart"}
            if state.get("credits_authorization"):
                resident_session_credits.promote(current, state["credits_authorization"],
                                                replacement["current_binding"]["provider_session_ref"])
        next_state = {
            **state,
            "status": "cancelled" if cancel_requested else "failed" if failure else "completed",
            "phase": "cancelled" if cancel_requested else "failed" if failure else "completed",
            "provider": target_provider, "account_id": target_route,
            "restarted_by": request.actor, "restarted_at": resident_domain_common.now_iso(),
            "context_result": ("unchanged" if failure or cancel_requested else
                               "fresh" if state["context_strategy"] == "fresh" else
                               "summarized" if state.get("model_operation") else "preserved"),
        }
        if cancel_requested:
            next_state["cancelled_by"] = str(current_restart.get("cancelled_by") or request.actor)
            next_state["cancelled_at"] = str(current_restart.get("cancelled_at") or resident_domain_common.now_iso())
            if current_restart.get("cancelled_reason"):
                next_state["cancelled_reason"] = str(current_restart["cancelled_reason"])
        if failure:
            next_state["error"] = failure

        def commit(connection):
            # Only already admitted legacy restarts can replace model context.
            if not failure and not cancel_requested and state["context_strategy"] == "fresh":
                from management_portal.execution.execution_lifecycle import reset_provider_context
                reset_provider_context(connection, resident_id, actor_ref=request.actor, reset_at=state["submitted_at"])
            current["session_restart"] = next_state
            current["updated_at"] = resident_domain_common.now_iso()
            clear_policy = bool(step.get("quota_override") and current.get("credits_preparation_policy") == step["quota_override"])
            if clear_policy:
                current.pop("credits_preparation_policy")
            resident_record_domain.save_resident_record(current, commit_configuration=clear_policy or (not failure and not cancel_requested))
            transition = step["intake_transition_id"]
            transition_released = not str(transition).startswith("quota:") or not (failure or cancel_requested)
            if transition and transition_released and current.get("intake_transition_id") == transition:
                resident_input_queue_domain.commit_resident_intake_state(current, resident_state.INTAKE_OPEN)
            if not failure and not cancel_requested:
                from .work_recovery import resume_after_restart, set_recovery_entry
                if state.get("failed_message_id") and state.get("resume_failed_input") is False:
                    set_recovery_entry(current, state["failed_message_id"], disabled=True)
                    resident_record_domain.save_resident_record(current)
                elif state.get("resume_failed_input"):
                    resume_after_restart(current, next_state)
                    refreshed = resident_record_domain.find_resident(resident_id)
                    refreshed["session_restart"] = next_state
                    resident_record_domain.save_resident_record(refreshed)
        try:
            resident_catalog.get_catalog().state_store.database.write(commit)
        except Exception:
            if replacement is not None:
                resident_backend.restore_replaced_session(step["record"], replacement)
            raise
    resident_backend.discard_prepared_session(prepared_id)


def _supersede_session_restart(resident_id: str, actor_id: str, previous: Mapping[str, Any]) -> None:
    """Cancel the unfinished restart a new RestartSession replaces, then wait until its operation has ended.

    The Lineage coordinator finishes the cancelled operation (it cancels the restart's execution, keeps the
    source session and reopens intake); only then can the new restart be admitted.
    """

    _cancel_session_restart(resident_id, actor_id, str(previous.get("restart_id") or ""), reason="superseded")
    deadline = time.monotonic() + SESSION_RESTART_SUPERSEDE_SECONDS
    while resident_record_domain.lifecycle_operations().pending(resident_id):
        if time.monotonic() >= deadline:
            raise resident_domain_common.ResidentSessionConflictError(
                "上一次 Session 重启仍在取消，本次重启未执行，请稍后重试。",
                code="resident.session_restart_in_progress", restart=dict(previous),
            )
        time.sleep(0.25)


def cancel_resident_session_restart(
    resident_id: str,
    actor: str,
    restart_id: str,
) -> dict[str, Any]:
    """Cancel one accepted Session migration without consulting quota."""
    from . import access as resident_access

    actor_id = canonical_actor_id(actor)
    if not actor_id:
        raise ValueError("需要登录后取消 Session 迁移")
    target = resident_record_domain.resolve_resident_runtime_target(resident_id, actor_id, require_visible=True)
    if not resident_access.can_manage(target.record, actor_id):
        raise manage_refusal(target.record)
    return _cancel_session_restart(target.resident_id, actor_id, restart_id)


def _cancel_session_restart(
    resident_id: str,
    actor_id: str,
    restart_id: str,
    *,
    reason: str = "",
) -> dict[str, Any]:
    from . import access as resident_access

    expected_restart_id = str(restart_id or "").strip()
    if not expected_restart_id:
        raise ValueError("restart_id required")
    with resident_record_domain.state_lock(resident_id):
        current = copy.deepcopy(resident_record_domain.find_resident(resident_id) or {})
        if not current:
            raise KeyError("resident not found")
        if not resident_access.can_manage(current, actor_id):
            raise manage_refusal(current)
        state = copy.deepcopy(current.get("session_restart") or {})
        if state.get("restart_id") != expected_restart_id:
            raise resident_domain_common.ResidentSessionConflictError(
                "Session 迁移记录已变化，请刷新后重试。",
                code="resident.session_restart_changed",
                restart=state,
            )
        if state.get("operation") == "clear_context":
            from management_portal import permission_system
            if not permission_system.allows(actor_id, "ClearContext", {"resident_id": resident_id}):
                raise PermissionError("取消上下文清空需要 ClearContext 管理权限")
        from .deferred_restart import cancel as cancel_deferred
        cancelled = cancel_deferred(current, expected_restart_id)
        if cancelled is not None:
            cancelled.pop("context_before_clear", None)
            return cancelled
        if state.get("status") == "cancelled":
            state.pop("context_before_clear", None)
            return state
        if state.get("status") not in {"accepted", "cancelling"}:
            raise ValueError("当前没有可取消的 Session 迁移")
        if state.get("status") == "accepted":
            now = resident_domain_common.now_iso()
            state = {
                **state,
                "status": "cancelling",
                "phase": "cancelling",
                "cancelled_by": actor_id,
                "cancelled_at": now,
                **({"cancelled_reason": reason} if reason else {}),
            }
            current["session_restart"] = state
            current["updated_at"] = now
            resident_record_domain.save_resident_record(current)
    execution_id = str(state.get("execution_id") or "")
    if execution_id:
        try:
            execution_port.service().cancel(
                execution_id,
                actor=str(state.get("submitted_by") or actor_id),
                reason="resident_session_restart_cancelled",
                performed_by=actor_id,
            )
        except KeyError:
            pass
    return copy.deepcopy(state)
