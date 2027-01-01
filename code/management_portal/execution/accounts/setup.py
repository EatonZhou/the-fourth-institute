"""Provider-neutral onboarding observations and real execution checks.

Runtime installation, credentials and role mappings retain their existing
owners. A check is an ordinary durable Execution, never a second model client.
"""
from __future__ import annotations

import logging
import json

from management_common.terminal_status import TERMINAL_STATUSES
from management_portal.hatg.contracts import InstructionError, invalid, not_found
from . import registrations as registrations; from ..providers import updates as provider_updates
from .accounts import default_execution_accounts
from ..client import ExecutionClient
from ..contracts import ExecutionRequest, SessionOptions
from ..providers.catalog import AGENT_PROVIDERS
from ..providers.account_probes import account_probe
from ..providers.account_probes import direct_api_options
from ..activity_redaction import redact_sensitive_mapping
from ..providers.failures import failure_code, is_egress_block_failure, is_network_failure, is_usage_limit_failure
from ..scheduler.rows import ACCOUNT_CHECK_DEADLINE_CODE
from management_portal.execution.providers.provider_transport_diagnostics import sanitize_transport_observation

logger = logging.getLogger(__name__)


def account(account_id):
    row = registrations.registration(account_id)
    if not row:
        raise not_found("执行账号不存在")
    return row


def route(row):
    return row["config"]["api_id"] if account_probe(row["provider"]).direct else row["route_id"]


def catalog(row):
    return default_execution_accounts().runtime_catalog(
        route(row) if account_probe(row["provider"]).direct else row["account_id"], backend=row["provider"])


def signature(row):
    from management_portal.execution.providers.model_api_store import api_version
    return {"registration_version": row["version"],
            "api_version": api_version(row["config"]["api_id"]) if row["kind"] == "api_profile" else None}


_local_catalog = None


def attach_catalog_reader(reader):
    """Use the in-process monitor when serving Execution instructions locally."""
    global _local_catalog
    _local_catalog = reader


def observed_account_catalog(account_id):
    if _local_catalog is not None:
        return _local_catalog(account_id)
    from ..service_client import get_execution_service
    snapshot = get_execution_service().accounts(force_refresh=False)
    for account in snapshot.get("accounts", ()):
        if account.get("account_id") == account_id:
            catalog = account.get("selection_catalog") or {}
            return catalog if catalog.get("fresh") else {}
    return {}


def get_setup(inv):
    from .login import observed_login_state
    row = account(inv.argument("account_id"))
    preparation = provider_updates.observed_preparation(row["provider"])
    runtime_ready = preparation["status"] == "ready"
    login = observed_login_state(row)
    definition = AGENT_PROVIDERS.get(row["provider"])
    result = {"account_id": row["account_id"], "provider": row["provider"], "enabled": row["enabled"],
              "runtime_ready": runtime_ready, "preparation": preparation,
              "login_state": login, "supports_tools": bool(definition and "portal_tools" in definition.harness),
              "operations": sorted(definition.operations) if definition else [],
              "models": [], "default_model": "", "catalog_error": ""}
    try:
        if row["kind"] == "subscription_login" and account_probe(row["provider"]).observed_subscription_catalog:
            info = observed_account_catalog(row["account_id"]) if runtime_ready else {}
            if not info.get("models"):
                result["catalog_error"] = "尚无模型目录观察。"
        else:
            info = catalog(row)
        result.update(models=info.get("models", []), default_model=info.get("default_model", ""))
    except Exception as exc:
        # Expected before the runtime is prepared; afterwards it needs a look.
        logger.log(logging.WARNING if runtime_ready else logging.DEBUG, "Model catalog of account %s unavailable (%s)",
                   row["account_id"], type(exc).__name__)
        result["catalog_error"] = "模型列表尚未加载；完成授权后，点击“测试并完成”启动后台并验证连接。"
    return {"setup": result}


def check(inv):
    row = account(inv.argument("account_id"))
    if not row["enabled"]:
        raise invalid("请先启用执行账号")
    if not provider_updates.runtime_available(row["provider"]):
        raise InstructionError("instruction.conflict", "请先准备运行环境", details={"reason": "account.runtime_missing"})
    from management_portal import permission_system
    can_configure = permission_system.allows(inv.caller, "UpdateProviderAccountConfiguration",
                                             {"account_id": row["account_id"]})
    probe = account_probe(row["provider"])
    # Ordinary account use cannot start services or refresh native configuration.
    info = probe.prepare(row, catalog) if can_configure and probe.prepare else None
    model = inv.argument("model") or ""
    if not probe.discovers_model:
        model = model or (info if info is not None else catalog(row)).get("default_model", "")
        if not model:
            raise invalid("请选择模型")
    options = {"model": model, "allow_subagents": False}
    if probe.direct:
        from ..resident.configuration import validate_api_settings
        validate_api_settings(route(row), {"model": model}, {})
        options.update(direct_api_options(route(row)))
    elif not probe.discovers_model:
        AGENT_PROVIDERS[row["provider"]].validate_settings(route(row), model)
    # A scratch cwd prevents the test from encountering the operator's project
    # instructions. It is retained while the durable execution is in flight.
    cwd = provider_updates.STATE_ROOT / "account-checks" / row["account_id"]
    cwd.mkdir(parents=True, exist_ok=True)
    direct = probe.direct
    if probe.turn_timeout_seconds is not None:
        options["turn_timeout_seconds"] = probe.turn_timeout_seconds
    if not direct:
        definition = AGENT_PROVIDERS[row["provider"]]
        settings = definition.runtime_adapter().defaults(definition, {"model": model})
        if probe.permission_preset:
            settings["permission_preset"] = probe.permission_preset
        options.update(is_owner=True, runtime_settings={**settings, "model": model, "allow_subagents": False})
        if not route(row):
            # The shared service has an empty native route. Its registration
            # ID still explicitly selects this account; a blank unqualified
            # request would invoke automatic subscription selection instead.
            options["provider_profile"] = row["account_id"]
    request = ExecutionRequest.new(
        actor=inv.caller, prompt="Reply with a short greeting. Do not call tools or access files or network.",
        service_type="chat_completion" if direct else "agent_session",
        provider=route(row) if direct else row["provider"], operation="generate" if direct else "turn",
        cwd=str(cwd), session=SessionOptions(backend_route_id="" if direct else route(row)),
        permission_profile="default" if direct else "owner", runtime_options=options,
        metadata={"provider_account_check": {"account_id": row["account_id"], "model": model, **signature(row)}})
    submission = ExecutionClient().submit(request)
    return {"execution_id": submission.execution_id, "status": "queued"}


def check_result(inv):
    return {"check": _check_result(inv.argument("account_id"), inv.argument("execution_id"), inv.caller,
                                   include_verification_url=inv.argument("include_verification_url") is True)}


_CHECK_FAILURES = {
    "verification_required": ("测试未通过：Anthropic 要求验证此账号。", "请由账号持有人登录 Anthropic，按验证门户的提示完成操作后，再测试连接。"),
    "google_verification_required": ("登录已成功，Google 要求进一步验证账号。", "请账号持有人使用同一 Google 账号完成验证，再点“测试并完成”。"),
    "authentication": ("测试未通过：服务商拒绝了身份认证。", "请编辑已登记的模型 API，核对 API Key 与 Base URL 是否属于同一服务商，再重新测试；无需重新注册。"),
    "login": ("测试未通过：服务商拒绝了账号授权。", "请重新登录该订阅账号，再测试连接。"),
    "access_denied": ("测试未通过：服务商拒绝访问。", "请在服务商控制台检查模型权限和访问限制；此结果不能单独判定 API Key 无效。"),
    "not_found": ("测试未通过：服务商未找到请求的接口或模型。", "请核对 Base URL、模型名称和所选 Agent 运行器需要的协议；Base URL 不要包含 /chat/completions。"),
    "model": ("测试未通过：服务商无法提供所选模型。", "请核对模型名称，并在服务商控制台确认该账号具有模型权限。"),
    "quota": ("测试未通过：服务商报告账号额度不足。", "请在服务商控制台查看余额或套餐额度，恢复额度后重新测试。"),
    "rate_limit": ("测试未通过：服务商限制了此次请求。", "请稍后重试；若持续出现，请在服务商控制台查看请求频率限制和账号额度。"),
    "provider_unavailable": ("测试未通过：服务商或网关暂时不可用。", "请稍后重试；若持续出现，请联系接口服务商并提供下方 HTTP 状态码。"),
    "request_rejected": ("测试未通过：服务商不接受本次请求。", "请核对模型名称和接口协议是否匹配所选 Agent 运行器；不要仅因此更换 API Key。"),
    "timeout": ("测试未通过：等待服务商响应超时。", "请检查运行 Portal 的电脑能否连接服务商、网络代理是否正常，再重试。"),
    "check_deadline": ("接入测试已超时结束。", "请检查账号额度、运行环境与网络状态后重试。"),
    "tls": ("测试未通过：无法建立安全连接。", "请检查运行 Portal 的电脑的系统时间、证书与代理配置，不要关闭证书校验。"),
    "network": ("测试未通过：Portal 无法连接服务商。", "请检查运行 Portal 的电脑的网络、Base URL 和代理配置，再重试。"),
    "invalid_response": ("测试未通过：接口返回了无法解析的响应。", "请确认 Base URL 指向模型 API，接口协议与所选运行器匹配，而非网页或登录页。"),
    "empty_reply": ("接口调用已完成，但没有返回可用的文本回复。", "请确认接口协议和模型名称正确，模型支持文本回复后重试。"),
    "cancelled": ("本次接入测试已取消。", "登记仍然保留。请点击“测试并完成”重新测试。"),
    "runtime": ("测试未通过：Agent 运行器未能恢复执行。", "请重试；若仍失败，请提供下方测试编号以检查运行器后台日志。"),
    "unknown": ("测试失败，现有诊断尚不能确定原因。", "请复制下方测试编号和失败类别交给管理员排查；无需重新注册或再次发送 API Key。"),
}


def _check_failure(snapshot, row):
    """Project existing execution evidence, never expose provider bodies or credentials."""
    result = snapshot.get("result") or {}
    transport = sanitize_transport_observation((result.get("error_details") or {}).get("provider_transport")) or {}
    http_status = (transport.get("response") or {}).get("http_status")
    kind = transport.get("error_kind")
    verification_required = account_probe(row.get("provider")).verification_required
    code = failure_code(result)
    status = snapshot.get("status")
    if code == ACCOUNT_CHECK_DEADLINE_CODE:
        reason = "check_deadline"
    elif status == "cancelled" or result.get("status") == "cancelled":
        reason = "cancelled"
    elif status == "completed" and not (result.get("error") or result.get("error_code")) and result.get("status") != "failed":
        reason = "empty_reply"
    elif code == "google_verification_required":
        reason, http_status = code, 403
    elif verification_required and verification_required(result):
        reason = "verification_required"
    elif is_usage_limit_failure(result):
        reason = "quota"
    elif http_status == 401 or code in {"invalid_api_key", "authentication_error", "unauthorized"}:
        reason = "login" if row["kind"] == "subscription_login" else "authentication"
    elif http_status == 403 or is_egress_block_failure(result):
        reason = "access_denied"
    elif code == "model_not_found":
        reason = "model"
    elif http_status == 404:
        reason = "not_found"
    elif http_status == 429:
        reason = "rate_limit"
    elif http_status and http_status >= 500:
        reason = "provider_unavailable"
    elif http_status and 400 <= http_status < 500:
        reason = "request_rejected"
    elif code == 'provider_turn_deadline' or kind in {"timeout", "read_timeout"}:
        reason = "timeout"
    elif kind == "tls_error":
        reason = "tls"
    elif kind in {"connection_error", "url_error"} or is_network_failure(result):
        reason = "network"
    elif kind == "invalid_json":
        reason = "invalid_response"
    elif code in {"provider_recovery_exhausted", "provider_runtime_missing",
                  "provider_runtime_launch_failed", "provider_runtime_startup_failed", "provider_runtime_startup_timeout"}:
        reason = "runtime"
    else:
        reason = "unknown"
    message, next_step = _CHECK_FAILURES[reason]
    return {"message": message, "next_step": next_step,
            "diagnostic": {"reason": reason, "http_status": http_status}}


def _check_log(snapshot, row, response):
    """Bounded diagnostic log from this authorized check, not arbitrary host logs."""
    result = snapshot.get("result") or {}
    scheduler = snapshot.get("scheduler") or {}
    report = redact_sensitive_mapping({
        "execution_id": snapshot["execution_id"], "account_id": row["account_id"],
        "runner": row["provider"], "model": response["model"], "status": snapshot.get("status"),
        "submitted_at": scheduler.get("created_at") or None,
        "message": response["message"], "next_step": response["next_step"],
        "diagnostic": response["diagnostic"],
        "error_recorded": bool(result.get("error") or result.get("error_code")),
    })
    # Provider errors can embed arbitrary response bodies or unlabelled credentials.
    # Include only the classified failure and allowlisted transport observations.
    report["transport"] = sanitize_transport_observation((result.get("error_details") or {}).get("provider_transport"))
    code = failure_code(result)
    if code in {"provider_runtime_missing", "provider_runtime_launch_failed",
                "provider_runtime_startup_failed", "provider_runtime_startup_timeout"}:
        report["runtime_failure"] = code
    return json.dumps(report, ensure_ascii=False, indent=2)


def _check_result(account_id, execution_id, actor, *, include_verification_url=False):
    row = account(account_id)
    snapshot = ExecutionClient().status(execution_id, actor=actor)
    checked = (snapshot.get("request", {}).get("metadata") or {}).get("provider_account_check") or {}
    if checked.get("account_id") != row["account_id"]:
        raise invalid("该执行不属于所选账号的接入测试")
    current = all(checked.get(key) == value for key, value in signature(row).items())
    status = snapshot.get("status", "unknown")
    result = snapshot.get("result") or {}
    output = result.get("output") or {}
    # Connectivity does not depend on exact wording, language or punctuation.
    # Do not coerce an error object or other non-text output into a reply.
    has_reply = isinstance(output, dict) and any(
        isinstance(output.get(key), str) and output[key].strip()
        for key in ("message", "text", "output_text"))
    failed = bool(result.get("error") or result.get("error_code")) or result.get("status") in {"failed", "cancelled"}
    passed = status == "completed" and has_reply and not failed and current and row["enabled"]
    model = checked.get("model", "")
    if account_probe(row["provider"]).discovers_model and not model:
        observed = output.get("model") if has_reply else None
        model = observed.strip() if isinstance(observed, str) else ""
        passed = passed and bool(model)
    queue_reason = (snapshot.get("scheduler") or {}).get("queue_reason", "") if status == "queued" else ""
    waiting = {"capacity": "账号正在处理其他任务，测试排队中。"}.get(queue_reason, "正在等待账号执行测试…")
    response = {"execution_id": snapshot["execution_id"], "status": status, "passed": bool(passed),
                "model": model, "configuration_current": current,
                "message": "测试通过" if passed else "配置已变化，请重新测试" if not current else waiting,
                "queue_reason": queue_reason, "next_step": "", "diagnostic": None, "log": ""}
    if current and queue_reason == "quota_reserve":
        quota = (snapshot.get("scheduler") or {}).get("quota_reserve") or {}
        if not quota.get("fresh") or quota.get("status") == "unknown":
            response.update(message="尚未取得该账号的新鲜完整额度读数，测试正在等待额度确认。",
                            next_step="等待账号监控刷新；若持续无更新，请检查账号监控服务。",
                            diagnostic={"reason": "quota_unconfirmed"})
        elif quota.get("used_up"):
            response.update(message="该账号的订阅额度已用完，测试正在等待额度恢复。",
                            next_step="等待服务商额度恢复，或选择其他有额度的账号。",
                            diagnostic={"reason": "quota_exhausted"})
        else:
            response.update(message="该账号剩余额度已达到保护阈值，测试正在等待额度恢复。",
                            next_step="等待额度恢复到保护阈值以上，或选择其他账号。",
                            diagnostic={"reason": "quota_reserved"})
    if not row["enabled"]:
        response["message"] = "账号已停用，请启用后重新测试。"
    elif current and not passed and status in TERMINAL_STATUSES:
        response.update(_check_failure(snapshot, row))
    if not passed and status in TERMINAL_STATUSES:
        response["log"] = _check_log(snapshot, row, response)
    # Keep the challenge out of execution records, logs and ordinary status reads.
    if include_verification_url and (response["diagnostic"] or {}).get("reason") == "google_verification_required":
        from management_portal import permission_system
        resolve = account_probe(row["provider"]).verification_url
        if resolve and permission_system.allows(actor, "GetProviderAccountLogin", {"account_id": account_id}):
            url = resolve(account_id, result)
            if url:
                response["verification_url"] = url
    return response


HANDLERS = {"GetProviderAccountSetup": get_setup,
            "CheckProviderAccount": check, "GetProviderAccountCheck": check_result}
