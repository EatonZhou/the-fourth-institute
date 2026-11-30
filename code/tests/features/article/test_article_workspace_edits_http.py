"""Registered Article editing routes against a real local checkout.

:module: workflow.article
"""
import hashlib
import json
import subprocess
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer

import pytest

from management_portal import permission_system
from management_portal.features.article import registry
from management_portal.web import http_auth, serve_management_portal, web_resources
from tests.support.permission_test_support import Fact, permissions


def test_workspace_edits_and_git_over_http(tmp_path, monkeypatch):
    article_id = "article_0123456789ab"
    target = tmp_path / "main.tex"
    target.write_text("first")
    actor = "alice"
    hints = []
    readers = []
    monkeypatch.setattr(registry, "_article_source_context", lambda _: ({}, {}, tmp_path))
    monkeypatch.setattr(http_auth, "_get_session_username", lambda _: actor)
    monkeypatch.setattr(http_auth, "_check_session", lambda _: True)
    monkeypatch.setattr(web_resources, "_require_resource", lambda rid, who: readers.append((rid, who)))
    monkeypatch.setattr(permission_system, "allows_roles",
                        lambda who, roles: who == "alice" and roles == [("@contributor", article_id)])
    monkeypatch.setattr(web_resources, "_notify_resource_index", lambda **hint: hints.append(hint))
    hint = {"resource_id": article_id, "resource_type": "article", "kind": "updated"}

    with ThreadingHTTPServer(("127.0.0.1", 0), serve_management_portal.Handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()

        def post(action, payload, content_type="application/json"):
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            url = f"http://127.0.0.1:{server.server_port}/api/articles/{article_id}/{action}"
            req = urllib.request.Request(url, data=body, headers={"Content-Type": content_type})
            try:
                response = urllib.request.urlopen(req, timeout=10)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                return response.status, json.load(response)

        try:
            assert post("git/init", {})[0] == 200
            assert (tmp_path / ".git").is_dir()
            for key, value in (("user.name", "Fixture"), ("user.email", "fixture@example.invalid")):
                subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)
            actor = "viewer"
            assert post("git/stage", {"paths": "invalid", "actor": "alice"})[0] == 403
            assert post("entries", {"kind": "file", "path": "refused"})[0] == 403
            assert not (tmp_path / "refused").exists()
            actor = "alice"
            status, error = post("git/stage", {"paths": "invalid"})
            assert (status, error["error"], error["code"]) == (409, "paths must be a list", "operation.conflict")
            assert not hints
            revision = hashlib.sha256(target.read_bytes()).hexdigest()
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(post, "file", {"path": "main.tex", "content": text,
                                       "expected_revision": revision}) for text in ("one", "two")]
                results = dict(f.result() for f in futures)
            assert results[409]["code"] == "revision_conflict"
            assert results[409]["current_revision"] == results[200]["revision"] == hashlib.sha256(target.read_bytes()).hexdigest()
            assert post("entries", {"kind": "directory", "path": " sections "})[0] == 201
            assert post("entries", {"kind": "directory", "path": "sections"})[0] == 409
            data = (b"--up\r\nContent-Disposition: form-data; name=\"directory\"\r\n\r\nsections\r\n"
                    b"--up\r\nContent-Disposition: form-data; name=\"file\"; filename=\"n.tex\"\r\n"
                    b"Content-Type: application/octet-stream\r\n\r\nuploaded\r\n--up--\r\n")
            assert post("upload", data, "multipart/form-data; boundary=up")[0] == 201
            assert (tmp_path / "sections/n.tex").read_bytes() == b"uploaded"
            assert post("git/stage", {"paths": ["main.tex", "sections/n.tex"]})[0] == 200
            assert post("git/commit", {"message": "manuscript", "actor": "other"})[0] == 200
            committed = subprocess.check_output(["git", "-C", str(tmp_path), "show", "HEAD:main.tex"])
            assert committed == target.read_bytes()
            assert hints == [hint] * 3
            assert post("git/branch", {"name": "draft", "create": True})[0] == 200
            assert subprocess.check_output(["git", "-C", str(tmp_path), "branch", "--show-current"]).strip() == b"draft"
            assert hints == [hint] * 4
            assert {rid for rid, _ in readers} == {article_id}
            assert [who for _, who in readers].count("viewer") == 2
        finally:
            server.shutdown()
            worker.join()


def test_workspace_settings_notifications_follow_persisted_changes(tmp_path, monkeypatch, permissions):
    from management_portal.features.article import build_store, workspace

    article_id = "article_0123456789ab"
    actor = "resident_fedcba987654"
    permissions.place(Fact("resident", actor), Fact("article", article_id))
    permissions.grant(actor, article_id)
    (tmp_path / "main.tex").write_text(r"\documentclass{article}")
    monkeypatch.setattr(registry, "_article_source_context", lambda _: ({}, {"primary_file": "main.tex"}, tmp_path))
    receipts = []

    def record_update(**hint):
        receipts.append((hint, build_store.settings(article_id)))

    editor = workspace.ArticleWorkspaceEditor(article_id, actor, notify_index=record_update)
    result = editor.apply("settings", {"auto_compile": True})
    assert result["auto_compile"] is True
    assert len(receipts) == 1
    hint, stored = receipts[0]
    assert hint == {"resource_id": article_id, "resource_type": "article", "kind": "updated"}
    assert stored["auto_compile"] is True and stored["primary_file"] == "main.tex"
    with pytest.raises(ValueError, match="unsupported LaTeX compiler"):
        editor.apply("settings", {"compiler": "invalid"})
    assert build_store.settings(article_id) == stored and len(receipts) == 1
