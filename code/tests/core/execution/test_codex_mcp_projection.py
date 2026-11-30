""":module: execution.providers"""
from types import SimpleNamespace
from unittest.mock import Mock

from management_portal.execution.providers.codex.app_server_mcp import CodexMcpConfig
from management_portal.execution.providers.codex_app_server_protocol import config_fingerprint
from management_portal.execution.providers.codex.backend import CodexBackend


def projection():
    return {"fingerprint": "tool-revisions", "observations": [], "servers": [
        {"ref": "tool_a", "name": "files", "startup_timeout_seconds": 120,
         "transport": {"type": "stdio", "command": "node", "args": ["server"], "cwd": "/fixture",
                       "env": {"KEY": "fake-private-value"}}},
        {"ref": "tool_b", "name": "search", "startup_timeout_seconds": 95, "tool_timeout_seconds": 360,
         "transport": {"type": "streamable_http", "url": "https://fixture.invalid/mcp",
                       "headers": {"Authorization": "fake-private-value"}}}]}


def test_resident_thread_config_includes_only_native_fields_and_uses_digest(monkeypatch):
    """真实运行配置入口使用执行者身份，原生键与压缩、goal 的配置指纹一致。"""
    from management_portal.execution.resident import mcp_projection; from management_portal.execution.providers.codex import backend as codex_backend
    projected = Mock(return_value=projection())
    monkeypatch.setattr(mcp_projection, "projected_mcp", projected)
    monkeypatch.setattr(codex_backend, "may_inherit_portal_database", lambda request: False)
    monkeypatch.setattr(CodexBackend, "_execution_context_path", lambda *a, **kw: "/fixture/context")
    options = {"native_mcp_refs": ["tool_a", "tool_b"]}
    request = SimpleNamespace(runtime_options=options, metadata={"resident_id": "resident_demo"})
    config = CodexBackend._runtime_thread_config(request)
    projected.assert_called_once_with("resident_demo", "codex", options)
    assert config["mcp_servers"] == {
        "files": {"command": "node", "args": ["server"], "cwd": "/fixture", "env": {"KEY": "fake-private-value"},
                  "startup_timeout_sec": 120, "default_tools_approval_mode": "approve"},
        "search": {"url": "https://fixture.invalid/mcp", "http_headers": {"Authorization": "fake-private-value"},
                   "startup_timeout_sec": 95, "tool_timeout_sec": 360, "default_tools_approval_mode": "approve"}}
    before = config_fingerprint(config)
    assert len(bytes.fromhex(before)) == 32
    request.runtime_options = {**options, "goal": {"action": "set"}}
    assert config_fingerprint(CodexBackend._runtime_thread_config(request)) == before
    projected.return_value["fingerprint"] = "changed"
    assert config_fingerprint(CodexBackend._runtime_thread_config(request)) != before


def test_thread_observations_use_safe_states_for_inventory_and_notifications(tmp_path):
    """线程状态分页、缺失条目与启动通知只写枚举和已选择的工具引用。"""
    from management_portal.execution.providers.codex_app_server_client import CodexAppServerClient
    client = CodexAppServerClient(tmp_path / "socket")
    emit = Mock()
    config = CodexMcpConfig({}, projection(), emit)
    client.rpc.request = Mock(side_effect=[
        {"thread": {"id": "thread"}},
        {"data": [{"name": "unselected"}], "nextCursor": "next"},
        {"data": [{"name": "files", "runtimeStatus": "connected"}]}])
    client.start_thread({"config": config})
    assert client.rpc.request.call_args_list[1].args == ("mcpServerStatus/list", {
        "threadId": "thread", "detail": "toolsAndAuthOnly"})
    assert client.rpc.request.call_args_list[2].args[1]["cursor"] == "next"
    client.events.dispatch_notification("mcpServer/startupStatus/updated", {
        "threadId": "thread", "name": "files", "status": "failed",
        "failureReason": "reauthenticationRequired", "error": "fake-private-value"})
    assert [call.args for call in emit.call_args_list] == [
        ("resident_mcp_observation", {"ref": "tool_a", "observation": "found", "reason": "mcp_ready"}),
        ("resident_mcp_observation", {"ref": "tool_b", "observation": "missing", "reason": "mcp_server_missing"}),
        ("resident_mcp_observation", {"ref": "tool_a", "observation": "unknown", "reason": "mcp_authentication_required"})]
    assert client.threads._configs["thread"] == config_fingerprint(config)


def test_rpc_discards_provider_error_that_quotes_configuration(tmp_path):
    """Provider 拒绝配置时，包含假凭据的详细错误不会交给上层日志。"""
    import pytest
    from management_portal.execution.providers.codex_app_server_protocol import CodexAppServerError
    from management_portal.execution.providers.codex_app_server_client import CodexAppServerClient
    rpc = CodexAppServerClient(tmp_path / "socket").rpc
    rpc._transport = Mock()
    rpc.send = lambda message: rpc.dispatch_message({
        "id": message["id"], "error": {"message": "bad field fake-private-value"}})
    with pytest.raises(CodexAppServerError) as failure:
        rpc.request("thread/start", {"config": CodexMcpConfig({}, projection(), None)})
    assert str(failure.value) == "Codex rejected the native MCP configuration"


def test_loaded_thread_keeps_projection_across_compaction_and_goal(tmp_path):
    """原生投影未变时，压缩和 goal 共用已加载的线程；凭据轮换后只重载一次。"""
    from management_portal.execution.providers.codex_app_server_client import CodexAppServerClient
    client = CodexAppServerClient(tmp_path / "unused")
    config = CodexBackend._thread_config({}, projection())
    client.rpc.request = Mock(side_effect=[
        {"thread": {"id": "thread"}}, {"data": []}])
    client.start_thread({"config": config})
    client.threads.mark_materialized("thread")
    from management_portal.execution.providers.codex_app_server_compaction import CompactionProgress
    from unittest.mock import patch
    calls = []

    def respond(method, params, **kwargs):
        calls.append(method)
        if method == "thread/compact/start":
            client.work.compactions["thread"].event.set()
        return {}

    client.rpc.request = respond
    with patch.object(CompactionProgress, "observe_provider_state", return_value=None):
        client.compact_thread("thread", config=config)
    goal_config = CodexBackend._thread_config({"goal": {"action": "get"}}, projection())
    client.goals._load_thread("thread", cwd="/fixture", config=goal_config, dynamic_tool_handler=None,
                              cancellation_requested=None)
    assert calls == ["thread/compact/start"]
    changed = projection()
    changed["fingerprint"] = "rotated"
    client.goals._load_thread("thread", cwd="/fixture", config=CodexBackend._thread_config({}, changed),
                              dynamic_tool_handler=None, cancellation_requested=None)
    assert calls[1:] == ["thread/unsubscribe", "thread/resume", "mcpServerStatus/list"]
