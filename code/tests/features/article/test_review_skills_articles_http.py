"""HTTP contracts for review, skill, and article routes.

:module: workflow.article
"""

from types import SimpleNamespace
from unittest.mock import ANY, Mock
from urllib.parse import urlparse

from management_portal.web import serve_management_portal as portal
from management_portal.features.article import files as article_files, git as article_git
from management_portal.web import http_auth, http_files, http_request_body, http_responses, web_resources


def _route(method: str, path: str):
    matches = [
        route for route in portal._portal_route_definitions()
        if route.method == method and route.path == path
    ]
    assert len(matches) == 1
    return matches[0]




def test_article_git_route_preserves_conflict_status_and_actor(monkeypatch):
    """文章 Git 暂存冲突时接口返回 409，并以会话用户检查资源权限"""
    require_resource = Mock()
    stage = Mock(side_effect=ValueError("index conflict"))
    monkeypatch.setattr(http_auth, "_get_session_username", lambda request: "alice")
    monkeypatch.setattr(http_request_body, "_read_request_json", lambda request: {"paths": ["main.tex"]})
    monkeypatch.setattr(http_responses, "_serve_json", lambda request, status, value: (status, value))
    monkeypatch.setattr(web_resources, "_require_resource", require_resource)
    monkeypatch.setattr(article_git,"stage_article_git_paths", stage)

    route = _route("POST", "/api/articles/{article_id}/git/{action}")
    path = "/api/articles/article_0123456789ab/git/stage"
    result = route.handler(SimpleNamespace(), urlparse(path), "ignored", route.template_params(path))
    assert result == (409, {"error": "index conflict"})
    require_resource.assert_called_once_with("article_0123456789ab", "alice")
    stage.assert_called_once_with("article_0123456789ab", ["main.tex"], staged=True)


def test_article_write_routes_need_contributor_not_only_viewer(monkeypatch):
    """文章保存、新建、上传、设置、编译和停止只有 viewer 角色时返回 403，不触及后端"""
    from management_portal.features.article import build as article_build, settings as article_settings; from management_portal import permission_system

    roles = Mock(return_value=False)
    save, compile_, stop = Mock(), Mock(), Mock()
    monkeypatch.setattr(http_auth, "_get_session_username", lambda request: "alice")
    monkeypatch.setattr(http_request_body, "_read_request_json", lambda request: {})
    monkeypatch.setattr(http_responses, "_serve_json", lambda request, status, value: (status, value))
    monkeypatch.setattr(web_resources, "_require_resource", Mock())
    monkeypatch.setattr(permission_system, "allows_roles", roles)
    monkeypatch.setattr(article_files, "write_article_file", save)
    monkeypatch.setattr(article_settings, "update_article_settings", save)
    monkeypatch.setattr(article_build, "compile_article_pdf", compile_)
    monkeypatch.setattr(article_build, "stop_article_compile", stop)

    for action in ("file", "entries", "upload", "settings", "compile", "stop", "install-dependencies"):
        route = _route("POST", f"/api/articles/{{article_id}}/{action}")
        path = f"/api/articles/article_0123456789ab/{action}"
        status, _body = route.handler(SimpleNamespace(headers={}), urlparse(path), "ignored", route.template_params(path))
        assert status == 403, action
    roles.assert_called_with("alice", [("@contributor", "article_0123456789ab")])
    save.assert_not_called()
    compile_.assert_not_called()
    stop.assert_not_called()


def test_article_files_get_uses_registered_route_and_session_actor(monkeypatch):
    """文章文件列表接口经注册路由以会话用户检查权限后返回文件"""
    require_resource = Mock()
    first = {"entries": [{"path": "main.tex", "type": "file"}], "next_cursor": "next+page=", "truncated": True}
    listing = Mock(return_value=first)
    monkeypatch.setattr(http_auth, "_get_session_username", lambda request: "alice")
    monkeypatch.setattr(web_resources, "_require_resource", require_resource)
    monkeypatch.setattr(http_responses, "_serve_json", lambda request, status, value: (status, value))
    monkeypatch.setattr(article_files,"list_article_files", listing)

    route = _route("GET", "/api/articles/{article_id}/files")
    path = "/api/articles/article_0123456789ab/files"
    assert route.handler(SimpleNamespace(), urlparse(path), "ignored", route.template_params(path)) == (
        200, first,
    )
    require_resource.assert_called_once_with("article_0123456789ab", "alice")
    listing.assert_called_once_with("article_0123456789ab", cursor=None, limit=2500)

    require_resource.reset_mock()
    listing.reset_mock()
    last = {"entries": [{"path": "references.bib", "type": "file"}], "next_cursor": None, "truncated": False}
    listing.return_value = last
    paged = urlparse(path + "?cursor=next%2Bpage%3D&limit=1")
    assert route.handler(SimpleNamespace(), paged, "ignored", route.template_params(path)) == (200, last)
    require_resource.assert_called_once_with("article_0123456789ab", "alice")
    listing.assert_called_once_with("article_0123456789ab", cursor="next+page=", limit=1)

    # A continuation still authenticates; revoked access cannot reuse a prior page.
    require_resource.reset_mock()
    listing.reset_mock()
    require_resource.side_effect = PermissionError("article access revoked")
    status, error = route.handler(SimpleNamespace(), paged, "ignored", route.template_params(path))
    assert status == 403
    assert error["code"] == "operation.forbidden"
    assert error["message"] == "article access revoked"
    assert error["commit_state"] == "not_committed"
    require_resource.assert_called_once_with("article_0123456789ab", "alice")
    listing.assert_not_called()


def test_article_raw_get_keeps_media_response_and_resource_check(monkeypatch):
    """文章原始文件接口检查资源权限后按媒体类型流式返回文件"""
    require_resource = Mock()
    resolve = Mock(return_value="/articles/main.tex")
    media = Mock(return_value="streamed")
    monkeypatch.setattr(http_auth, "_get_session_username", lambda request: "alice")
    monkeypatch.setattr(web_resources, "_require_resource", require_resource)
    monkeypatch.setattr(article_files,"resolve_article_raw_file", resolve)
    monkeypatch.setattr(http_files, "_media_content_type", lambda path: "text/plain")
    monkeypatch.setattr(http_files, "_serve_media_file", media)

    route = _route("GET", "/api/articles/{article_id}/raw")
    path = "/api/articles/article_0123456789ab/raw?path=main.tex"
    assert route.handler(SimpleNamespace(), urlparse(path), "ignored", route.template_params(urlparse(path).path)) == "streamed"
    require_resource.assert_called_once_with("article_0123456789ab", "alice")
    resolve.assert_called_once_with("article_0123456789ab", "main.tex")
    media.assert_called_once_with(ANY, "/articles/main.tex", "text/plain")


def test_article_git_history_get_keeps_error_status(monkeypatch):
    """文章 Git 历史接口无权限时返回 403 并传递 limit 参数"""
    monkeypatch.setattr(http_auth, "_get_session_username", lambda request: "alice")
    monkeypatch.setattr(web_resources, "_require_resource", Mock())
    monkeypatch.setattr(http_responses, "_serve_json", lambda request, status, value: (status, value))
    history = Mock(side_effect=PermissionError("history denied"))
    monkeypatch.setattr(article_git,"article_git_history", history)

    route = _route("GET", "/api/articles/{article_id}/git/history")
    path = "/api/articles/article_0123456789ab/git/history?limit=3"
    assert route.handler(SimpleNamespace(), urlparse(path), "ignored", route.template_params(urlparse(path).path)) == (
        403, {"error": "history denied"},
    )
    history.assert_called_once_with("article_0123456789ab", limit=3)
