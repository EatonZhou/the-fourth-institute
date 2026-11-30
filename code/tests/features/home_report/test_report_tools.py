"""Report Tool receipts remain bound to the fixed revision and current viewer.

:module: resource.service
:design: decision_e3ced6d30f6b
"""
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from management_portal.features.home_report import report_web_isa, revision_actions
from management_portal.hatg.catalog import instruction_catalog
from management_portal.web import asgi
from tests.support.home_report_persistence_test_support import KEY, RID, create, reports
from tests.support.security_http_support import session_headers, session_resolver


def test_report_tool_rechecks_access_to_revision_on_replay(
    reports, registered_portal_tools, permission_system_off, monkeypatch,
):
    store, state = reports
    create(store)
    monkeypatch.setattr(report_web_isa, "ReportStore", lambda: store)
    monkeypatch.setattr(revision_actions, "ReportStore", lambda: store)
    def update_resource(actor):
        def call(name, args):
            assert name == "UpdateResource"
            return store.refresh(args["resource_id"], actor, args["changes"]["expected_revision"])
        return call
    monkeypatch.setattr(revision_actions, "isa_reader", update_resource)
    assert report_web_isa.HANDLERS.keys().isdisjoint(instruction_catalog())
    path = "/api/tools/execute"
    app = Starlette(routes=[Route(path, asgi.tools_api, methods=["POST"])])
    app.state.resolve_browser_session = session_resolver("alice")

    def payload(name, args, **fields):
        return {"tool": "builtin:home_report", "operation": name, "arguments": args, **fields}

    with TestClient(app, base_url="http://localhost", headers=session_headers()) as client:
        client.headers["Origin"] = "http://localhost"
        old = client.post(path, json=payload("GetReportByOrigin", {"origin_key": KEY}))
        assert old.status_code == 200, old.text
        assert old.json()["result"]["report"]["revision"] == 1
        call = payload("RefreshReportRevision", {"report_id": RID, "expected_revision": 1}, idempotency_key="same-revision")
        first = client.post(path, json=call)
        assert first.status_code == 200, first.text
        assert first.json()["result"]["revision"] == 2
        replay = client.post(path, json=call)
        assert replay.status_code == 200, replay.text
        assert replay.json()["replayed"] and replay.json()["result"] == first.json()["result"]
        assert len(store.record(RID)["revisions"]) == 2
        state["deny_report"] = True
        assert client.post(path, json=call).status_code == 403
