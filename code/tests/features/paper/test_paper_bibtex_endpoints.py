"""
:module: workflow.paper
"""
import json
import urllib.error
import urllib.request

import pytest

from management_portal.web import http_auth; from management_portal.features.paper import http as http_paper, bibtex as paper_bibtex; from management_portal.resources import tool_gateway as tools
from management_portal.hatg.catalog import declaration
from management_portal.hatg.contracts import InstructionContext, InstructionError
from tests.support.resource_portal_routes_test_support import _server

ONE = "paper_000000000001"
TWO = "paper_000000000002"


def test_authenticated_http_and_tool_body_agree(monkeypatch, registered_portal_tools):
    auth = {"username": "sample_admin"}
    monkeypatch.setattr(http_auth, "_get_agent_api_auth", lambda request: auth)
    monkeypatch.setattr(http_paper, "authorize_api", lambda request, a, **kwargs: a["username"])
    seen = []
    def readable(self, ids, *, actor):
        seen.append(actor)
        return {ONE}
    monkeypatch.setattr(paper_bibtex.ResourceAccessPolicy, "readable_ids", readable)
    monkeypatch.setattr(paper_bibtex.PAPER_STORE, "manifest_for_paper_id", lambda identifier, **kwargs:
                        (None, {"paper_id": identifier, "title": "中文 & Demo", "year": "2026", "authors": ["张三"]}))
    server, thread, origin = _server()
    def send(payload):
        return urllib.request.urlopen(urllib.request.Request(origin + "/paper/api/bibtex/export",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}))
    try:
        with send({"paper_ids": [ONE, TWO]}) as response:
            body = json.load(response)
        assert body["paper_ids"] == [ONE]
        assert {"paper_id": TWO, "code": "unavailable"} in body["warnings"]
        for payload in ({}, {"paper_ids": [], "favorites": True}, {"paper_ids": [ONE], "actor": "bob"}):
            with pytest.raises(urllib.error.HTTPError) as invalid:
                send(payload)
            assert invalid.value.code == 400
        context = InstructionContext(caller="sample_admin", entry="cli")
        result = tools.execute({"tool": "builtin:paper", "operation": "ExportPaperBibtex", "arguments": {"paper_ids": [ONE, TWO]}}, context)
        assert result["status"] == "committed", result
        assert result["result"] == body
        paper_id = registered_portal_tools["builtin:paper"]["resource_id"]
        by_id = tools.execute({"tool": paper_id, "operation": "ExportPaperBibtex",
                               "arguments": {"paper_ids": [ONE, TWO]}}, context)
        assert by_id["result"] == body
        wrong_tool = tools.execute({"tool": paper_id, "operation": "GetPulse", "arguments": {}}, context)
        assert wrong_tool["error"]["code"] == "instruction.unknown"
        assert json.loads(json.dumps(result, ensure_ascii=False))["result"]["bibtex"].encode("utf-8") == body["bibtex"].encode("utf-8")
        with pytest.raises(InstructionError):
            declaration("ExportPaperBibtex")
        assert set(seen) == {"sample_admin"}
        with pytest.raises(InstructionError):
            tools.tool_declarations()["ExportPaperBibtex"].validate_arguments({"paper_ids": [ONE], "actor": "bob"})
        assert not tools.tool_declarations()["ExportPaperBibtex"].mutates
        auth.clear()
        with pytest.raises(urllib.error.HTTPError) as missing:
            send({"paper_ids": []})
        assert missing.value.code == 401
        with pytest.raises(InstructionError):
            InstructionContext(caller="", entry="cli")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
