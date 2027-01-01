""":module: workflow.repository
:feature-defaults: core
"""
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from management_common import inflight
from management_portal.execution.chat.completion_service import _budget_resident_chat
from management_portal.features.repo import workspace_ai, workspace_auto_commit
from management_portal.resources import resource_lineages
from management_portal.society_service.resident import handoff


@pytest.mark.parametrize("window", [16384, 32768])
def test_commit_bounds_all_evidence_before_delivery(monkeypatch, window):
    """大清单、转义字符和差异共同受预算约束，提交依据仍包含每类材料。"""
    monkeypatch.setattr(workspace_ai, "_commit_llm_config", lambda _: {
        "api_id": "test", "model": "test", "timeout_s": 30, "context_window": window,
    })
    monkeypatch.setattr(resource_lineages, "resolve_resource_lineage", lambda **_: "lineage_test")
    send = Mock(return_value={"message": '{"subject":"Update files","reason":"Test changes"}'})
    monkeypatch.setattr(handoff, "run_resident_completion", send)
    context = dict(repo_name="demo", repo_id="repo_test", branch="main", change_count=500,
                   status="M first.py\n" * 6000, diff_stat="文件 | 12\n" * 8000,
                   diff='diff --git a b\n' + '"\\\n' * 54000 + "+last")
    workspace_ai._generate_commit_message(context, actor="alice")
    request = send.call_args.kwargs
    prompt = request["user_prompt"]
    assert all(part in prompt for part in ["demo", "main", "500", "M first.py", "文件 | 12", "diff --git", "+last"])
    messages = [{"role": "system", "content": "x" * window},
                {"role": "system", "content": request["system_prompt"]},
                {"role": "user", "content": prompt}]
    assert _budget_resident_chat(messages, 2, {}, {"context_window": window},
                                 request["parameters"], None) == messages


def test_concurrent_requests_share_one_snapshot(tmp_path, monkeypatch):
    """同一用户并发请求同一份变更时只处理一次快照。"""
    repo_id = "repo_0123456789ab"
    monkeypatch.setattr(workspace_auto_commit, "_checkout", lambda _: ({}, tmp_path))
    monkeypatch.setattr(workspace_auto_commit, "_status_payload", lambda _: {"conflict_count": 0, "dirty": True})
    monkeypatch.setattr(workspace_auto_commit, "_remote_names", lambda _: [])
    monkeypatch.setattr(workspace_auto_commit, "_branch_name", lambda _: "main")
    monkeypatch.setattr(workspace_auto_commit, "_commit_change_context", lambda *_: {"repo_id": repo_id})
    entered, joined = Event(), Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout=5)

    def generate(*args, **kwargs):
        entered.set()
        assert joined.wait(5)
        return {"subject": "Update README", "reason": "Explain usage"}

    monkeypatch.setattr(inflight, "Future", ObservedFuture)
    send = Mock(side_effect=generate)
    monkeypatch.setattr(workspace_auto_commit, "_commit_snapshot", send)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(workspace_auto_commit.auto_commit_repo, repo_id, actor="alice")
        assert entered.wait(5)
        second = pool.submit(workspace_auto_commit.auto_commit_repo, repo_id, actor="alice")
        assert first.result() == second.result()
    send.assert_called_once()


def test_kimi_k3_repo_requests_use_json_without_legacy_temperature():
    cfg = {"model": "kimi-k3", "default_parameters": {"temperature": 1, "model": "old"}}
    assert workspace_ai._repo_parameters(cfg, max_tokens=700, temperature=0.2) == {
        "max_tokens": 700, "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"}}
    assert cfg["default_parameters"]["temperature"] == 1
