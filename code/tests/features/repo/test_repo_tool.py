"""Repo page Tool contracts through the gateway, a Web kernel and real Git.

:module: workflow.repository
:design: decision_6476c69b33da
"""
import pytest

from management_common.portal.database import portal_database
from management_portal.hatg import routing
from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionContext
from management_portal.hatg.kernel import InstructionKernel, OwnerBinding
from management_portal.features.repo import tool_handlers, workspace_descriptions
from management_portal.resources import tool_gateway
from tests.support.permission_test_support import permissions  # noqa: F401
from tests.support.isa_test_support import installed_instruction_store
from tests.support.repo_workspace_backend_test_support import _repo


@pytest.fixture
def repo_tool(tmp_path, monkeypatch, registered_portal_tools):
    repo_id, checkout = _repo(tmp_path)
    catalog = {name: declaration for name, declaration in instruction_catalog(scope="tool").items()
               if declaration.tool == "repo"}
    assert catalog.keys() == tool_handlers.HANDLERS.keys()
    assert "builtin:repo" in {tool["tool_key"] for tool in tool_gateway.list_tools("editor")["tools"]}
    kernel = InstructionKernel(OwnerBinding("web", handlers=tool_handlers.HANDLERS), catalog=catalog,
                               store=installed_instruction_store(portal_database(schema="repo_tool")),
                               authorize=lambda *_: None)
    monkeypatch.setattr(routing, "kernel_for", lambda owner: kernel if owner == "web" else None)
    def visible(target, actor):
        if target != repo_id or actor not in {"reader", "editor"}:
            raise PermissionError("private repo")
    monkeypatch.setattr(tool_handlers.web_resources, "_require_resource", visible)
    monkeypatch.setattr(tool_handlers.permission_system, "allows", lambda actor, action, args:
                        actor == "editor" and action == "UpdateResource" and args == {"resource_id": repo_id})
    changes = []
    monkeypatch.setattr(tool_handlers.web_resources, "_notify_resource_index", lambda **args: changes.append(args))

    def call(name, args=None, *, actor="editor", key=None, batch=False):
        arguments = dict(args or {})
        if not batch:
            arguments["repo_id"] = repo_id
        return tool_gateway.execute({"tool": "builtin:repo", "operation": name, "arguments": arguments,
                                     **({"idempotency_key": key} if key else {})}, InstructionContext(actor, "web"))

    return repo_id, checkout, changes, call


def test_repo_reads_and_domain_authorization(repo_tool):
    repo_id, _, changes, call = repo_tool
    reads = [
        ("GetRepoWorkspace", {}, "current_branch"),
        ("ListRepoTree", {"limit": 1}, "next_cursor"),
        ("ReadRepoFile", {"path": "README.md"}, "content"),
        ("GetRepoStatistics", {}, "id"),
        ("SearchRepoFiles", {"query": "app"}, "results"),
        ("ListRepoCommits", {"limit": 1}, "commits"),
        ("GetRepoCommit", {"sha": "HEAD"}, "id"),
        ("GetRepoBlame", {"path": "README.md"}, "lines"),
    ]
    for name, args, field in reads:
        result = call(name, args, actor="reader")
        assert result["status"] == "committed", result
        assert field in result["result"]["data"]
    assert call("GetRepoWorkspace", actor="outsider")["error"]["code"] == "instruction.forbidden"
    assert call("ListRepoCredentials", actor="reader")["error"]["code"] == "instruction.forbidden"
    assert call("ReadRepoFile", {"path": "missing"})["error"]["code"] == "instruction.not_found"
    assert call("ReadRepoFile", {"path": "README.md", "actor": "editor"})["error"]["code"] == "instruction.invalid_arguments"
    assert call("GetRepoAutomationStatus", {"repo_ids": [repo_id]}, batch=True)["result"]["data"]["repos"][0]["id"] == repo_id
    assert not changes


def test_repo_save_replay_cas_and_commit(repo_tool):
    _, checkout, changes, call = repo_tool
    args = {"path": "README.md", "content": "", "expected_hash":
            call("ReadRepoFile", {"path": "README.md"})["result"]["data"]["hash"]}
    assert call("WriteRepoFile", args, actor="reader")["error"]["code"] == "instruction.forbidden"
    first = call("WriteRepoFile", args, key="save")
    assert first["status"] == "committed", first
    again = call("WriteRepoFile", args, key="save")
    assert again["replayed"] and again["result"] == first["result"]
    assert len(changes) == 1 and (checkout / "README.md").read_bytes() == b""
    assert call("WriteRepoFile", {**args, "content": "draft"}, key="save")["error"]["code"] == "instruction.idempotency_conflict"
    assert call("WriteRepoFile", args, key="stale")["error"]["code"] == "instruction.conflict"
    assert call("GetRepoDiff", {"path": "README.md"})["status"] == "committed"
    assert call("CommitRepoChanges", {"message": "save empty file", "description": ""}, key="commit")["status"] == "committed"


def test_repo_batch_checks_all_before_generation(repo_tool, monkeypatch):
    repo_id, _, changes, call = repo_tool
    def generate(repo_ids, *, actor, force, provider_id):
        assert repo_ids == [repo_id] and actor == "editor" and not force and not provider_id
        return {"generated_count": 1, "repos": [{"id": repo_id}], "errors": [], "skipped": []}
    monkeypatch.setattr(workspace_descriptions, "generate_repo_descriptions", generate)
    for ids, code in [([], "instruction.invalid_arguments"), ([repo_id, "repo_aaaaaaaaaaaa"], "instruction.forbidden")]:
        assert call("GenerateRepoDescriptions", {"repo_ids": ids}, batch=True)["error"]["code"] == code
    assert call("GenerateRepoDescriptions", {"repo_ids": [repo_id]}, batch=True, key="describe")["status"] == "committed"
    assert len(changes) == 1


def test_repo_real_http_model_failure_and_replay(repo_tool, monkeypatch):
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from management_portal.web import asgi

    repo_id, _, _, _ = repo_tool
    monkeypatch.setattr(asgi, "_instruction_principal", lambda _: ("editor", "web"))
    monkeypatch.setattr(asgi, "_same_origin", lambda _: True)
    attempts = []
    def unavailable(*args, **kwargs):
        attempts.append(True)
        raise tool_handlers.workspace_ai.RepoDescriptionGenerationError("fixture provider failed")
    monkeypatch.setattr(workspace_descriptions, "generate_repo_descriptions", unavailable)
    path = "/api/tools/execute"
    with TestClient(Starlette(routes=[Route(path, asgi.tools_api, methods=["POST"])])) as client:
        for replay in (False, True):
            response = client.post(path, json={"tool": "builtin:repo", "operation": "GenerateRepoDescriptions",
                                               "arguments": {"repo_ids": [repo_id]}, "idempotency_key": "model"})
            assert response.status_code == 502, response.text
            body = response.json()
            assert body["replayed"] == replay
            assert body["error"]["code"] == "instruction.bad_gateway"
            assert body["error"]["details"]["reason"] == "repo.model_generation_failed"
    assert attempts == [True]


def test_execution_records_omit_source_git_output_and_credentials(repo_tool, monkeypatch):
    from tests.support.repo_workspace_backend_test_support import _git

    repo_id, checkout, _, call = repo_tool
    source = "source-marker-東京" * 8000
    file = call("CreateRepoEntry", {"path": "note.txt", "content": source}, key="create")
    assert file["status"] == "committed", file
    assert set(file["result"]["receipt"]) <= {"id", "path", "kind", "hash"}
    assert call("ReadRepoFile", {"path": "note.txt"})["result"]["data"]["content"] == source
    _git(checkout, "remote", "add", "origin", str(checkout))
    requests = []
    def sync(_checkout, *_args, actor, credential, **kwargs):
        requests.append((actor, credential))
        return "git-output-marker" * 4000, {"saved": False, "used_saved": False, "credential_id": ""}
    monkeypatch.setattr(tool_handlers.workspace_operations, "_network_git", sync)
    credential = {"username": "fixture-user-marker", "secret": "fixture-secret-marker"}
    args = {"operation": "fetch", "remote": "origin", "credential": credential}
    first = call("SyncRepo", args, key="sync")
    assert first["status"] == "committed", first
    again = call("SyncRepo", args, key="sync")
    assert again["replayed"] and first["result"] == again["result"] and requests == [("editor", credential)]
    db = portal_database(schema="repo_tool")
    with db.read() as connection:
        rows = connection.execute("SELECT row_to_json(e)::text AS document FROM instruction_executions e").fetchall()
    assert len(rows) >= 2
    for record in rows:
        row = record["document"]
        assert all(marker not in row for marker in ("source-marker", "git-output-marker", *credential.values()))
        assert len(row.encode()) < 4096
    # Read the workspace under current resource authorization after the write.
    assert call("GetRepoWorkspace", actor="reader")["result"]["data"]["id"] == repo_id
    assert call("GetRepoWorkspace", actor="outsider")["error"]["code"] == "instruction.forbidden"


def test_scheme_checks_each_batch_target_and_revocation(permissions):
    from management_portal import permission_system
    from management_portal.hatg.contracts import InstructionError
    from management_portal.permission_system.facts import Fact
    first, second = "repo_f00000000001", "repo_f00000000002"
    permissions.place(Fact("repo", first), Fact("repo", second))
    permissions.grant("reader", first, "@read")
    context = InstructionContext("reader", "web")
    catalog = instruction_catalog(scope="tool")
    permission_system.authorize_instruction(catalog["ReadRepoFile"], {"repo_id": first}, context)
    permissions.grant("reader", second, "@read")
    permission_system.authorize_instruction(catalog["GetRepoAutomationStatus"], {"repo_ids": [first, second]}, context)
    permissions.deny("reader", second, "@read")
    permissions.deny("reader", first, "@write")
    permissions.deny("reader", first, "@manage")
    for name, args in [("ListRepoCredentials", {"repo_id": first}), ("WriteRepoFile", {"repo_id": first}),
                       ("GetRepoAutomationStatus", {"repo_ids": [first, second]})]:
        with pytest.raises(InstructionError) as failure:
            permission_system.authorize_instruction(catalog[name], args, context)
        assert failure.value.code == ("instruction.forbidden" if catalog[name].mutates else "instruction.not_found")
    permissions.deny("reader", first, "@read")
    with pytest.raises(InstructionError):
        permission_system.authorize_instruction(catalog["ReadRepoFile"], {"repo_id": first}, context)


def test_repo_sync_and_build_status_at_http_boundary(repo_tool, monkeypatch, tmp_path):
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from management_portal.web import asgi
    from tests.support.repo_workspace_backend_test_support import _git

    repo_id, checkout, _, _ = repo_tool
    _git(checkout, "remote", "add", "origin", str(checkout))
    (checkout / "main.tex").write_text("fixture")
    monkeypatch.setattr(asgi, "_instruction_principal", lambda _: ("editor", "web"))
    monkeypatch.setattr(asgi, "_same_origin", lambda _: True)
    monkeypatch.setattr(tool_handlers.workspace_latex, "DEFAULT_BUILD_ROOT", tmp_path / "build")
    def challenge(*args, **kwargs):
        raise tool_handlers.git.GitAuthenticationRequired("authentication required", challenge={
            "repo_id": repo_id, "remote": "origin", "operation": "fetch", "rejected": False})
    monkeypatch.setattr(tool_handlers.workspace_operations, "_network_git", challenge)
    def fail_build(self):
        raise RuntimeError("fixture compiler diagnostic")
    monkeypatch.setattr(tool_handlers.workspace_latex._RepoBuild, "check_preflight", fail_build)
    path = "/api/tools/execute"
    with TestClient(Starlette(routes=[Route(path, asgi.tools_api, methods=["POST"])])) as client:
        def post(name, args, key):
            return client.post(path, json={"tool": "builtin:repo", "operation": name,
                                           "arguments": {"repo_id": repo_id, **args}, "idempotency_key": key})
        sync = post("SyncRepo", {"operation": "fetch", "remote": "origin"}, "fetch")
        assert sync.status_code == 409
        assert sync.json()["error"]["details"]["auth_challenge"]["remote"] == "origin"
        failure = post("CompileRepoLatex", {"path": "main.tex"}, "build")
        assert failure.status_code == 422, failure.text
        assert failure.json()["error"]["details"]["report"]["status"] == "error"
        again = post("CompileRepoLatex", {"path": "main.tex"}, "build")
        assert again.json()["replayed"] and again.status_code == 422
        assert "log" not in again.json()["error"]["details"]["report"]
        current = post("GetRepoLatexBuild", {"path": "main.tex"}, "read")
        assert "fixture compiler diagnostic" in current.json()["result"]["data"]["log"]
