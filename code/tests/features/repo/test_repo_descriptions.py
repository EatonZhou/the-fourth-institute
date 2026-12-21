""":module: workflow.repository
:feature-defaults: core
"""
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event

from management_common import inflight
from management_portal.execution.chat.completion_service import _budget_resident_chat
from management_portal.features.repo import workspace_ai, workspace_descriptions as descriptions


def test_description_prompt_fits_with_resident_context():
    """批量简介保留每个仓库的身份，在注入 Resident 上下文后仍可投递。"""
    contexts = [
        dict(id=f"repo_{i:012d}", name=f"仓库{i}", project_ids=["project"],
             evidence=f"README {i}\n" + ('汉字"\\\n' * 1600 if i else "短文") + f"\n结构 {i}")
        for i in range(12)
    ]
    prompt = workspace_ai._description_prompt(contexts, 32768)
    for i, context in enumerate(contexts):
        assert prompt.count(f"## {context['id']}\n") == 1
        assert f"README {i}\n" in prompt
        assert f"结构 {i}" in prompt
    assert contexts[0]["evidence"] in prompt
    messages = [{"role": "system", "content": "x" * 33000},
                {"role": "user", "content": prompt}]
    assert _budget_resident_chat(messages, 1, {}, {"context_window": 32768},
                                 {"max_tokens": 1680}, None) == messages


def test_concurrent_board_requests_share_failures_but_later_refresh_can_retry(monkeypatch):
    """同一用户重复加载时共用结果，包括失败项。请求结束后允许刷新重试。"""
    started, joined = Event(), Event()
    calls = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout=5)

    def generate(requested, force, actor, provider_id, generator):
        calls.append(actor)
        started.set()
        assert joined.wait(5)
        return {"errors": [{"id": requested[0]}]}

    monkeypatch.setattr(inflight, "Future", ObservedFuture)
    monkeypatch.setattr(descriptions, "_generate_requested", generate)
    run = descriptions.generate_repo_descriptions
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run, ["repo_1"], actor="alice")
        assert started.wait(5)
        second = pool.submit(run, ["repo_1"], actor="alice")
        assert first.result(timeout=6) == second.result(timeout=6)
    assert calls == ["alice"]
    run(["repo_1"], actor="alice")
    assert calls == ["alice", "alice"]


def test_board_skips_exported_trees_before_git(monkeypatch):
    """纯源码目录无需 Git，自动补简介时跳过。"""
    monkeypatch.setattr(descriptions.resource_identity_backend, "get_repo_record",
                        lambda _: {"source_kind": "exported_tree"})
    result = descriptions.generate_repo_descriptions(["repo_1"])
    assert result["skipped"] == ["repo_1"]
    assert result["errors"] == []
