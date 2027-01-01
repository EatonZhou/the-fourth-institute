"""Article Git authorization, credential forwarding and index notifications.

:module: workflow.article
"""
import inspect
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.support.repo_case import repo_case_path  # noqa: F401 - disposable tmp_path
from management_portal.resources.git import scoped_git as scoped

from management_portal.features.article import git as article_git, registry as article_registry
from management_portal.features.article.http import ArticlesHttp
from management_portal.resources.git.git import GitAuthenticationRequired


def test_network_uses_current_actor_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(article_registry, "_article_source_context", lambda _: ({}, {}, tmp_path))
    monkeypatch.setattr(article_git.permission_system, "allows_roles", lambda *_: True)
    network = Mock(return_value={})
    monkeypatch.setattr(article_git.git_workspace_backend, "pull_scoped_git_workspace", network)
    credential = {"username": "git", "secret": "fixture-only"}
    article_git.pull_article_git("article_0123456789ab", actor="alice", credential=credential, remember=True)
    network.assert_called_once_with(
        tmp_path, article_id="article_0123456789ab", actor="alice", credential=credential, remember=True,
    )


def test_http_pull_authentication_and_access_denial(monkeypatch):
    require = Mock()
    deps = {name: Mock() for name in inspect.signature(ArticlesHttp).parameters}
    deps.update(respond=lambda request, status, data: (status, data), session_actor=lambda _: "alice",
                require_resource=require, read_json=lambda _: {"credential": {"secret": "fixture-only"}})
    owner = ArticlesHttp(**deps)
    challenge = {"kind": "git_auth_required", "host": "example.invalid"}
    pull = Mock(side_effect=GitAuthenticationRequired("Authentication required", challenge=challenge))
    monkeypatch.setattr(article_git, "pull_article_git", pull)
    params = {"article_id": "article_0123456789ab", "action": "pull"}
    status, value = owner.git(SimpleNamespace(), None, "ignored", params)
    assert status == 409 and value["auth_challenge"] == challenge
    require.assert_called_with(params["article_id"], "alice")
    assert pull.call_args.kwargs["actor"] == "alice"
    require.side_effect = PermissionError("denied")
    pull.reset_mock()
    assert owner.git(SimpleNamespace(), None, "ignored", params)[0] == 403
    pull.assert_not_called()


def test_viewer_cannot_start_network_pull(monkeypatch):
    monkeypatch.setattr(article_git.permission_system, "allows_roles", lambda *args: False)
    network = Mock()
    monkeypatch.setattr(article_git.git_workspace_backend, "pull_scoped_git_workspace", network)
    with pytest.raises(PermissionError):
        article_git.pull_article_git("article_0123456789ab", actor="viewer")
    network.assert_not_called()


def test_index_and_worktree_diffs_discard_and_newborn_repo(tmp_path):
    checkout = tmp_path / "article"
    subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
    path = checkout / "main.tex"
    path.write_text("staged\n")
    scoped.stage_scoped_git_paths(checkout, ["main.tex"], staged=True)
    path.write_text("working\n")
    index = scoped.scoped_git_diff(checkout, "main.tex", staged=True)["diff"]
    working = scoped.scoped_git_diff(checkout, "main.tex")["diff"]
    assert "+staged" in index and "+working" not in index
    assert "-staged" in working and "+working" in working
    scoped.discard_scoped_git_paths(checkout, ["main.tex"])
    assert path.read_text() == "staged\n"
    assert scoped.scoped_git_status(checkout)["staged_count"] == 1
    (checkout / "new.tex").write_text("new")
    scoped.discard_scoped_git_paths(checkout, ["new.tex"])
    assert not (checkout / "new.tex").exists()
    with pytest.raises(ValueError):
        scoped.discard_scoped_git_paths(checkout, ["../author/main.tex"])


@pytest.mark.parametrize("operation", ["fetch", "push", "sync", "branch", "discard"])
def test_scm_mutations_require_contributor(monkeypatch, operation):
    monkeypatch.setattr(article_git.permission_system, "allows_roles", lambda *args: False)
    with pytest.raises(PermissionError):
        article_git.run_article_git_operation("article_0123456789ab", operation, {}, actor="viewer")


@pytest.mark.parametrize("action", ["init", "stage", "commit", "discard", "branch", "fetch", "pull", "push", "sync"])
def test_http_git_mutations_deny_viewer(monkeypatch, action):
    deps = {name: Mock() for name in inspect.signature(ArticlesHttp).parameters}
    deps.update(respond=lambda request, status, data: (status, data), session_actor=lambda _: "viewer",
                read_json=lambda _: {}, require_resource=lambda *args: {})
    monkeypatch.setattr(article_git.permission_system, "allows_roles", lambda *args: False)
    status, result = ArticlesHttp(**deps).git(SimpleNamespace(), None, "ignored", {"article_id": "article_0123456789ab", "action": action})
    assert status == 403 and "协作权限" in result["error"]


def test_checkout_mutations_notify_after_successful_git_operations(monkeypatch):
    article_id = "article_0123456789ab"
    monkeypatch.setattr(article_git.permission_system, "allows_roles", lambda *_: True)
    change = Mock(side_effect=[{}, ValueError("invalid path")])
    monkeypatch.setattr(article_git, "_change_checkout", change)
    notify = Mock()
    article_git.run_article_git_operation(article_id, "discard", {}, actor="alice", notify_index=notify)
    with pytest.raises(ValueError, match="invalid path"):
        article_git.run_article_git_operation(article_id, "discard", {}, actor="alice", notify_index=notify)
    notify.assert_called_once_with(resource_id=article_id, resource_type="article", kind="updated")
