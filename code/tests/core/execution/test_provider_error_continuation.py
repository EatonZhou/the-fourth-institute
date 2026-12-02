"""After a recoverable Provider error an adapter reports a terminal fact.

The Harness feature ``provider_error_continue`` attaches the recovery policy;
every Adapter that declares ``error_continuation`` consumes it.

:module: resident.fork-handoff
:importance: P1
"""
from __future__ import annotations

from management_portal.execution.turn_continuation import ProviderTurnEnded

from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from management_portal.execution.providers.dsh import dsh_backend
from management_portal.execution.providers.kimi import backend as kimi_backend
from management_portal.execution.providers import continuation as provider_continuation
from management_portal.execution.contracts import ExecutionRecoveryDeferred
from management_portal.execution.harness.core import ProviderErrorRecoveryPolicy
from management_portal.execution.harness.capabilities import ERROR_CONTINUATION
from management_portal.execution.providers.catalog import AGENT_PROVIDERS
from management_portal.execution.providers.kimi_code_client import KimiCodeUnavailable
from tests.core.execution import capability_contracts

ANSWER = SimpleNamespace(response="done", session_id="session-1", turn_id="turn-1:continue1", usage={})


def _context(*, cancelled: bool = False) -> mock.Mock:
    context = mock.Mock()
    context.is_cancelled.return_value = cancelled
    context.execution_started_at = ""
    return context


def _invocation(*, policy: ProviderErrorRecoveryPolicy | None, used: int = 0, provider_profile: str = "deepseek_primary"):
    return SimpleNamespace(
        request=SimpleNamespace(
            runtime_options={"provider_profile": provider_profile, "tools": []}, operation="turn", input_media=(),
            execution_id="execution-1", cwd="/work", permission_profile="",
            session=SimpleNamespace(binding_id="resident:resident_x"),
        ),
        session=SimpleNamespace(backend_route_id=provider_profile, backend_session_id="session-1"),
        user_prompt="audit the module", system_context="", attach_system_context=False,
        is_new_backend_session=False,
        recovery_checkpoint=(
            {"provider_recovery_state": {"provider_error_continue_count": used}} if used else {}
        ),
        provider_error_recovery=policy,
        provider_event_processor=None,
        harness_tools=(),
        tool_batch_processor=None,
    )


def _run_native(
    calls: list[dict], outcomes: list, invocation, context, *,
    started: bool = True, provider_id: str = "dsh",
):
    """Run a native-socket turn (DSH unless ``provider_id`` says otherwise) whose client yields ``outcomes`` one call after another."""

    def run_turn(**kwargs):
        calls.append({key: kwargs[key] for key in ("prompt", "turn_id", "session_id")})
        if started:
            kwargs["event_callback"]({"method": "turn/started", "params": {
                "threadId": "session-1", "turn": {"id": kwargs["turn_id"]}}})
            kwargs["event_callback"]({"method": "thread/tokenUsage/updated", "params": {
                "threadId": "session-1", "tokenUsage": {}}})
            context.set_interrupt_target.assert_called_with("session-1", kwargs["turn_id"])
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    backend = dsh_backend.DshBackend()
    backend.provider_id = provider_id
    backend.client_factory = lambda: SimpleNamespace(run_turn=run_turn, close_session=lambda *a: {})  # type: ignore[method-assign]
    with mock.patch('management_portal.execution.native.harness_tools.prepare_tools', return_value=([], None)), \
            mock.patch.object(dsh_backend.DshBackend, "record_provider_compaction"), \
            mock.patch.object(dsh_backend.DshBackend, "observe_turn_usage", return_value=None), \
            mock.patch.object(dsh_backend.DshBackend, "prepare_native_session"):
        return backend.execute(invocation, context)


@pytest.mark.parametrize("provider", sorted(AGENT_PROVIDERS))
def test_every_backend_declares_continuation(provider: str) -> None:
    """Every declaring adapter reports turn-end evidence to the execution engine."""
    declared = ERROR_CONTINUATION in AGENT_PROVIDERS[provider].harness_capabilities()
    assert declared != capability_contracts.withheld(provider, ERROR_CONTINUATION)


def test_a_failed_turn_reports_facts_without_resubmission():
    calls = []
    with pytest.raises(ProviderTurnEnded) as ended:
        _run_native(calls, [RuntimeError("stream idle timeout")], _invocation(policy=ProviderErrorRecoveryPolicy(1)), _context())
    assert len(calls) == 1
    assert ended.value.error_details["reason"] == "provider_system_error"
    assert ended.value.error_details["input_received"] is True


@pytest.mark.parametrize("case", [
    "no_policy", "cancelled", "turn_not_started", "authentication", "usage_limit",
    "context_overflow", "request_error", "interrupted", "control_signal",
])
def test_a_turn_is_not_continued_when_it_cannot_or_must_not_be(case: str) -> None:
    """不能或不应继续的轮次不继续

    错误类型不允许或 Adapter 不支持时，失败的轮次不会被继续。
    """
    error: BaseException = RuntimeError("stream idle timeout")
    policy: ProviderErrorRecoveryPolicy | None = ProviderErrorRecoveryPolicy(1)
    used, cancelled, started = 0, False, True
    if case == "no_policy":
        policy = None
    elif case == "cancelled":
        cancelled = True
    elif case == "turn_not_started":
        started = False
    elif case == "authentication":
        error = RuntimeError("Claude Code turn failed: failed to authenticate")
    elif case == "usage_limit":
        error = RuntimeError("You've hit your usage limit")
    elif case == "context_overflow":
        error = RuntimeError("prompt is too long: 1200000 tokens")
    elif case == "request_error":
        error = ValueError("Selected route does not support images")
    elif case == "interrupted":
        error = InterruptedError("Agent tool execution cancelled")
    elif case == "control_signal":
        error = ExecutionRecoveryDeferred("retry later", retry_after_seconds=5)

    calls: list[dict] = []
    context = _context(cancelled=cancelled)
    with pytest.raises(type(error)) as raised:
        _run_native(calls, [error, ANSWER], _invocation(policy=policy, used=used), context, started=started)

    assert raised.value is error
    assert len(calls) == 1
    context.set_provider_recovery_state.assert_not_called()


KIMI_HOME = Path("/tmp/kimi")

def _run_kimi(client: SimpleNamespace, invocation, context):
    from management_portal.execution.providers import kimi_account_runtime

    # The invocation's route names a Kimi account; its client is the fake.
    with mock.patch.object(kimi_account_runtime, "client_for_route", return_value=client), \
            mock.patch.object(kimi_account_runtime, "remember_session"), \
            mock.patch.object(kimi_backend.KimiBackend, "record_provider_compaction"), \
            mock.patch.object(kimi_backend.KimiBackend, "observe_turn_usage", return_value=None), \
            mock.patch.object(kimi_backend.KimiBackend, "settle_portal_tools", return_value=[]):
        return kimi_backend.KimiBackend().execute(invocation, context)


def test_kimi_reports_an_accepted_failed_turn_to_the_engine():
    from management_portal.execution.providers.kimi_code_client import KimiCodeTurnFailed

    def fail(**kwargs):
        kwargs["event_callback"]({"method": "turn/started", "params": {"turn": {"id": "prompt-1"}}})
        raise KimiCodeTurnFailed("upstream 502")

    client = SimpleNamespace(home=KIMI_HOME, run_turn=mock.Mock(side_effect=fail))
    with pytest.raises(ProviderTurnEnded) as ended:
        _run_kimi(client, _invocation(policy=ProviderErrorRecoveryPolicy(1)), _context())
    assert ended.value.error_details["reason"] == "provider_system_error"
    assert ended.value.error_details["input_received"] is True
    client.run_turn.assert_called_once()


def test_a_kimi_turn_that_never_reached_the_provider_is_not_continued() -> None:
    """未到达 Provider 的 Kimi 轮次不继续

    Kimi 轮次的输入尚未送达 Provider 就失败时，不做继续。
    """
    client = SimpleNamespace(home=KIMI_HOME, run_turn=mock.Mock(side_effect=KimiCodeUnavailable("Kimi Code backend unavailable")))
    with pytest.raises(KimiCodeUnavailable):
        _run_kimi(client, _invocation(policy=ProviderErrorRecoveryPolicy(1)), _context())
    assert client.run_turn.call_count == 1


# What Claude Code reports while the host's VPS egress has failed over to the
# physical network and Anthropic refuses the location (10-07).
EGRESS_BLOCK = "Claude Code turn failed: Failed to authenticate. API Error: 403 Request not allowed"
# What it reports while the VPS tunnel is down and the host holds its default
# traffic closed.
NO_CONNECTION = "Claude Code turn failed: API Error: Unable to connect to API (ECONNRESET)"
# Claude Code's subscription route reaches Anthropic through the VPS egress;
# its DeepSeek route (deepseek_primary) reaches DeepSeek directly.
SUBSCRIPTION = "claude_subscription"


@pytest.fixture(autouse=True)
def claude_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    from management_portal.execution.providers import claude_provider_catalog

    monkeypatch.setattr(claude_provider_catalog, "catalog", lambda route: {
        "upstream_provider": "anthropic" if route == SUBSCRIPTION else "deepseek",
    })


@pytest.mark.parametrize(("error", "reason"), [(EGRESS_BLOCK, "egress_blocked"), (NO_CONNECTION, "egress_unreachable")])
def test_egress_outage_reports_route_for_the_execution_engine(error, reason):
    calls = []
    with mock.patch.object(provider_continuation, "egress_state", return_value="unreachable"), pytest.raises(ProviderTurnEnded) as ended:
        _run_native(calls, [RuntimeError(error)], _invocation(policy=ProviderErrorRecoveryPolicy(1), provider_profile=SUBSCRIPTION),
                    _context(), provider_id="claude")
    assert len(calls) == 1
    assert ended.value.error_details["reason"] == reason
    assert ended.value.error_details["upstream"] == "anthropic"


def test_the_egress_probe_tells_a_refused_location_from_a_served_one() -> None:
    """出口探测区分被拒地区与可用出口

    探测不带凭证访问 Anthropic API：任何 403 都表示地区被拒（不带凭证的请求不会因权限被拒），其他 HTTP 回答（如 401）表示出口可用，连接失败表示无法连接。

    :design: decision_5c62deb8253a
    """
    import io
    import urllib.error

    from management_portal.execution.providers import egress as provider_egress

    def answer(status: int, body: str, url: str = provider_egress.UPSTREAMS["anthropic"].probe_url):
        def urlopen(request, timeout):
            assert request.full_url == url
            raise urllib.error.HTTPError(request.full_url, status, "", {}, io.BytesIO(body.encode()))
        return urlopen

    refused = '{"type":"error","error":{"type":"forbidden","message":"Request not allowed"}}'
    served = '{"type":"error","error":{"type":"authentication_error","message":"x-api-key header is required"}}'
    with mock.patch.object(provider_egress.urllib.request, "urlopen", answer(403, refused)):
        assert provider_egress.egress_state("anthropic") == "blocked"
    with mock.patch.object(provider_egress.urllib.request, "urlopen", answer(403, "<html>Forbidden</html>")):
        assert provider_egress.egress_state("anthropic") == "blocked"
    with mock.patch.object(provider_egress.urllib.request, "urlopen", answer(401, served)):
        assert provider_egress.egress_state("anthropic") == "allowed"
    with mock.patch.object(provider_egress.urllib.request, "urlopen",
                           side_effect=urllib.error.URLError("Network is unreachable")):
        assert provider_egress.egress_state("anthropic") == "unreachable"
    # A service that serves every location is not refused for it.
    with mock.patch.object(provider_egress.urllib.request, "urlopen",
                           answer(403, "", provider_egress.UPSTREAMS["deepseek"].probe_url)):
        assert provider_egress.egress_state("deepseek") == "allowed"


def test_kimi_probe_uses_the_server_registry_and_profile(monkeypatch, tmp_path) -> None:
    """kimi 网络探测使用 Kimi 服务端 profile 对应的已登记模型 API 地址

    :module: platform.core
    :importance: P2
    """
    import urllib.error
    from management_portal.execution.providers import model_api_store
    from management_portal.execution.providers import egress as provider_egress

    from tests.support.instance_test_support import select_instance
    select_instance(monkeypatch, tmp_path / "instance", site={"deployment": {"kimi": {"provider_profile": "fixture"}}})
    # The profile the Kimi server would use is the registered model API row.
    assert model_api_store.create_api({"id": "fixture", "kind": "openai_compatible_chat", "enabled": True,
                                       "base_url": "https://fixture.example/v1/"}, "test")
    with mock.patch.object(provider_egress.urllib.request, "urlopen") as urlopen:
        urlopen.side_effect = urllib.error.HTTPError("", 401, "", {}, None)
        assert provider_egress.provider_network_state("kimi") == "allowed"
        assert urlopen.call_args.args[0].full_url == "https://fixture.example/v1/models"


def test_each_route_declares_the_service_it_reaches() -> None:
    """每条路线声明自己到达的服务

    Codex 到 OpenAI、Kimi 到 Moonshot、DSH 与 Claude 的 DeepSeek 路线到 DeepSeek、Claude 订阅路线到 Anthropic、Antigravity 到 Google；只有 Google 与 Anthropic 限制访问地点；每个 Provider 声明的服务都有探测入口。

    :module: execution.providers
    :design: decision_3948ce9b9443
    """
    from management_portal.execution.providers.egress import UPSTREAMS, route_upstream

    assert {name: route_upstream(name) for name in ("antigravity", "claude", "codex", "dsh", "kimi")} == {
        "antigravity": "google", "claude": "deepseek", "codex": "openai", "dsh": "deepseek", "kimi": "moonshot"}
    assert route_upstream("claude", SUBSCRIPTION) == "anthropic"
    # Every Provider names its service; Portal checks the egress of those it has a probe for.
    assert all(p.upstream for p in AGENT_PROVIDERS.values())
    assert sorted(name for name, upstream in UPSTREAMS.items() if upstream.location_restricted) == [
        "anthropic", "google"]


def test_only_the_refusal_for_the_location_counts_as_an_egress_block() -> None:
    """只有地区拒绝算出口被拒

    只有 403 Request not allowed 算出口被拒；401 凭证无效、其他 403 权限错误仍按凭证或权限错误处理，不续跑。

    :design: decision_5c62deb8253a
    """
    from management_portal.execution.providers.failures import is_egress_block_failure

    assert is_egress_block_failure(EGRESS_BLOCK)
    assert is_egress_block_failure(RuntimeError(EGRESS_BLOCK))
    assert not is_egress_block_failure("Claude Code turn failed: Failed to authenticate. API Error: 401 Invalid bearer token")
    assert not is_egress_block_failure("API Error: 403 permission_error: model not allowed for this organization")


def test_only_failures_to_reach_the_api_count_as_network_failures() -> None:
    """只有连不上 API 的错误算网络失败，出口拒绝与 5xx 错误不算

    :importance: P2"""
    from management_portal.execution.providers.failures import is_network_failure

    for message in (
        NO_CONNECTION,
        "API Error: Unable to connect to API. Check your internet connection",
        "API Error: Connection error.",
        "API Error: Request timed out.",
        "connect ETIMEDOUT 160.79.104.10:443",
        "getaddrinfo EAI_AGAIN api.anthropic.com",
    ):
        assert is_network_failure(message), message
        assert is_network_failure(RuntimeError(message)), message
    for message in (EGRESS_BLOCK, "API Error: 529 Overloaded", "API Error: 500 Internal server error"):
        assert not is_network_failure(message), message
