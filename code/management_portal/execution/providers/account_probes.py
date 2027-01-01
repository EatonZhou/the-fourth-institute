"""Readiness and diagnostics for explicit account checks. No model submissions here."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import subprocess
import sys
import time
from typing import Callable

from management_portal.hatg.contracts import InstructionError
from .failures import failure_message

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AccountProbe:
    direct: bool = False
    observed_subscription_catalog: bool = False
    prepare: Callable[[dict, Callable], dict | None] | None = None
    verification_required: Callable[[dict], bool] | None = None
    verification_url: Callable[[str, dict], str] | None = None
    discovers_model: bool = False
    permission_preset: str = ""
    turn_timeout_seconds: int | None = None


def direct_api_options(route):
    from .ai_provider_registry import shared_ai_provider_registry
    if shared_ai_provider_registry.get(route)["kind"] == "typesafe_system_one":
        return {"parameters": {"questions": {"greeting": {
            "type": "noul", "instructions": "Does the message request a greeting?"}}}}
    return {}


def _started_codex_catalog(row, catalog, *, timeout=30.0):
    """Wait for the socket after service start, without retrying model execution."""
    from management_portal.execution.providers.codex_app_server_client import client_for_socket
    from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerUnavailable
    from ..accounts.hosting import codex_socket_path

    deadline = time.monotonic() + timeout
    while True:
        try:
            if row.get("kind") == "api_profile":
                # Its catalog is local data; ask the app-server so the turn finds it listening.
                client_for_socket(codex_socket_path(row["account_id"])).request("account/read", {}, timeout=10.0)
            return catalog(row)
        except CodexAppServerUnavailable:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.1, remaining))


def _started_claude_catalog(row, catalog, *, timeout=30.0):
    from management_portal.execution.providers.claude_code_client import ClaudeCodeUnavailable, shared_client

    # A reusable SDK says nothing about the new instance's listening daemon.
    client = shared_client(row["route_id"])
    deadline = time.monotonic() + timeout
    while True:
        try:
            health = client.health()
            if health.get("backend") != "claude":
                raise ClaudeCodeUnavailable("Unexpected Claude daemon backend")
            # health's default profile may not be registered on a fresh site.
            # Validate this account's catalog; the durable check tests its login.
            return catalog(row)
        except ClaudeCodeUnavailable:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.1, remaining))


def prepare_codex(row, catalog):
    from ..accounts import hosting as account_hosting
    restarted = []
    if row["kind"] == "api_profile":
        # The home may predate the runtime or the Model API's current key;
        # an app-server whose configuration changes is restarted.
        from .codex.api_accounts import refresh
        restarted = refresh([row])
    # Registration may precede runtime preparation. Starting an already
    # running instance is idempotent and preserves its existing login.
    from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerUnavailable
    try:
        if row["account_id"] not in restarted:
            account_hosting.start_codex_instance(row["account_id"])
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Codex service start failed for %s (%s)", row["account_id"], type(exc).__name__)
        raise InstructionError("instruction.owner_unavailable",
            "Codex 本地后台启动失败。登录授权仍然保留；请重试“测试并完成”，若仍失败请检查该账号的后台服务日志。",
            details={"reason": "account.service_start_failed"}, retryable=True) from None
    try:
        # Process startup does not prove that the listening socket is ready.
        return _started_codex_catalog(row, catalog)
    except CodexAppServerUnavailable:
        raise InstructionError("instruction.owner_unavailable",
            "Codex 本地后台未能在规定时间内就绪。登录授权仍然保留；请重试“测试并完成”，若仍失败请检查该账号的后台服务日志。",
            details={"reason": "account.service_not_ready"}, retryable=True) from None


def prepare_claude(row, catalog):
    if not (sys.platform.startswith("linux") or sys.platform in {"win32", "darwin"}):
        return None
    from management_portal.execution.providers.service_units import start_claude_service
    from management_portal.execution.providers.claude_code_client import ClaudeCodeUnavailable
    try:
        start_claude_service()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Claude service start failed for %s (%s)", row["account_id"], type(exc).__name__)
        raise InstructionError("instruction.owner_unavailable",
            "Claude 本地后台启动失败。登录授权仍然保留；请重试“测试并完成”，若仍失败请检查本站后台服务日志。",
            details={"reason": "account.service_start_failed"}, retryable=True) from None
    try:
        return _started_claude_catalog(row, catalog)
    except ClaudeCodeUnavailable:
        raise InstructionError("instruction.owner_unavailable",
            "Claude 本地后台未能在规定时间内就绪。登录授权仍然保留；请重试“测试并完成”，若仍失败请检查本站后台服务日志。",
            details={"reason": "account.service_not_ready"}, retryable=True) from None


def prepare_kimi(row, catalog):
    if row["kind"] != "service":
        return None
    from management_portal.execution.providers.kimi_code_server import provider_profile_id, service_configured
    if not service_configured():
        raise InstructionError("instruction.conflict",
            f"Kimi 服务账号使用本站登记的 Kimi 模型 API（{provider_profile_id() or '站点设置 deployment.kimi.provider_profile 未配置'}）运行共享服务，本站还没有这个模型 API。"
            "请改用“订阅登录”接入 Kimi 会员账号，或用“模型 API 账号”填写 Kimi API Key。",
            details={"reason": "account.service_unconfigured"})
    from management_portal.execution.providers.service_units import start_kimi_service
    from management_portal.execution.providers.kimi_code_client import KimiCodeClient, KimiCodeUnavailable

    def wait_ready():
        deadline = time.monotonic() + 45
        while True:
            try:
                KimiCodeClient()._request("GET", "/sessions", timeout=2)
                return
            except KimiCodeUnavailable:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Kimi shared service did not become ready")
                time.sleep(.1)

    try:
        start_kimi_service(wait_ready=wait_ready)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Kimi shared service start failed (%s)", type(exc).__name__)
        raise InstructionError("instruction.owner_unavailable",
            "本站的 Kimi Code 共享服务未能就绪。请检查本站后台服务后重试；现有账号登记与授权保持不变。",
            details={"reason": "account.service_not_ready"}, retryable=True) from None
    return None


def antigravity_verification_url(account_id, result):
    from ..accounts.paths import account_home
    from .antigravity.history import verification_url
    details = result.get("error_details") or {}
    return verification_url(account_home("antigravity", account_id), details.get("verification_session", ""))


def claude_verification_required(result):
    # A failed turn can surface a generic error and preserve the provider's
    # explanation only in error_details.diagnostic.
    diagnostic = (result.get("error_details") or {}).get("diagnostic")
    for value in (failure_message(result), diagnostic):
        if not isinstance(value, str):
            continue
        message = value.casefold().replace("’", "'")
        if "your account can't receive replies from claude" in message and "anthropic verification portal" in message:
            return True
    return False


_ACCOUNT_PROBES = {
    "provider_api": AccountProbe(direct=True),
    "antigravity": AccountProbe(discovers_model=True, permission_preset="portal-tools-only",
                                verification_url=antigravity_verification_url),
    "codex": AccountProbe(observed_subscription_catalog=True, prepare=prepare_codex),
    "claude": AccountProbe(prepare=prepare_claude, verification_required=claude_verification_required),
    "kimi": AccountProbe(observed_subscription_catalog=True, prepare=prepare_kimi),
    "opencode": AccountProbe(turn_timeout_seconds=90),
}


def account_probe(provider: str | None) -> AccountProbe:
    return _ACCOUNT_PROBES.get(provider, AccountProbe())
