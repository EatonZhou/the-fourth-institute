"""Authenticated Test workbench reads against a real catalog and the Tool registry.

:module: operations.test-framework
"""
import json

from management_portal.features.test_framework import api, live_adapter, service
from management_portal.features.test_framework.catalog import CatalogRepository
from management_portal.features.test_framework.catalog_source import case_data_root
from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionContext
from management_portal.web import web_isa


def test_catalog_tool_reads_registered_sources_and_preserves_membership(tmp_path, monkeypatch, registered_portal_tools):
    from management_portal import society_service
    from management_portal.hatg.contracts import InstructionCall

    source = tmp_path / "tests/test_local.py"
    source.parent.mkdir()
    source.write_text('def test_local():\n    """本地演示用例"""\n    pass\n')
    root = case_data_root(tmp_path)
    root.mkdir(parents=True, exist_ok=True)
    descriptor = {"mode": "sandbox", "target": "/fixture", "steps": [{"action": "inspect"}]}
    entry = "tests/test_local.py::test_local"
    (root / "live_cases.json").write_text(json.dumps({"implementations": {entry: descriptor}}))
    owner = service.TestFrameworkService(state_root=tmp_path / "instance")
    owner.catalog = CatalogRepository(root=tmp_path)
    monkeypatch.setattr(api, "service", lambda **options: owner)
    monkeypatch.setattr(service, "ROOT", tmp_path)

    resident = "resident_123456789abc"
    lineage = "lineage_123456789abc"
    def member_check(group, actor):
        if (group, actor) != (lineage, resident):
            raise PermissionError("not a member")

    declarations = instruction_catalog(scope="tool")
    assert declarations["GetTestDemo"].tool == "test_framework"
    assert "GetTestDemo" not in instruction_catalog()
    # Exercise the installed Web owner through the same kernel used for Tools.
    kernel = web_isa.build_kernel()
    kernel.store.install()
    def call(name, args, actor="viewer"):
        return kernel.execute(InstructionCall(name, args), InstructionContext(actor, "web"))

    page = call("GetTestCatalog", {"projection": "page", "runners": ["pytest"], "limit": 1})
    assert page.status == "committed", page.error
    case_id = page.result["catalog"]["cases"][0]["id"]
    assert page.result["catalog"]["access"] == {"actor": "viewer", "can_operate": True}
    assert call("QueryTestCaseIds", {"runners": ["pytest"]}).result["case_ids"] == [case_id]
    case = call("GetTestCase", {"case_id": case_id}).result["case"]
    args = {"case_id": case_id, "implementation_id": case["implementations"][0]["id"]}
    assert call("GetTestCaseSource", args).result["source"]["content"] == source.read_text()
    assert call("GetTestDemo", {"case_id": case_id}).result == live_adapter.demo_descriptor(case_id)
    from types import SimpleNamespace
    with monkeypatch.context() as membership:
        directory = SimpleNamespace(lineage=SimpleNamespace(authorize_lineage_resident_principal=member_check))
        membership.setattr(society_service, "get_society_service", lambda: directory)
        assert call("GetTestDemo", {"case_id": case_id}, resident).error["code"] == "instruction.forbidden"
        assert call("GetTestDemo", {"case_id": case_id, "lineage_id": "lineage_aaaaaaaaaaaa"}, resident).error["code"] == "instruction.forbidden"
        assert call("GetTestDemo", {"case_id": case_id, "lineage_id": lineage}, resident).result["case_id"] == case_id
    assert call("GetTestCaseSource", {**args, "implementation_id": "unregistered"}).error["code"] == "instruction.not_found"
    assert call("GetTestCaseSource", {**args, "actor": "other"}).error["code"] == "instruction.invalid_arguments"

    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from management_portal.web import asgi
    from tests.support.security_http_support import session_headers, session_resolver

    url = "/api/tools/execute"
    app = Starlette(routes=[Route(url, asgi.tools_api, methods=["POST"])])
    app.state.resolve_browser_session = session_resolver("viewer")
    body = {"tool": "builtin:test_framework", "operation": "GetTestDemo", "arguments": {"case_id": case_id}}
    with TestClient(app, base_url="http://localhost") as client:
        assert client.post(url, json=body).status_code == 401
        client.headers.update(session_headers())
        assert client.post(url, json=body, headers={"Origin": "https://elsewhere.invalid"}).status_code == 403
        response = client.post(url, json=body, headers={"Origin": "http://localhost"})
        assert response.status_code == 200, response.text
        assert response.json()["result"] == live_adapter.demo_descriptor(case_id)
