"""Shared test fixtures for paper reader annotations."""
import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient



def selector(version='v1'):
    return dict(paper_id='paper_fixture', attachment_id='attachment_fixture', attachment_version=version)


def batch(operation='op1', revision='0', version='v1'):
    return dict(**selector(version), operation_id=operation, expected_revision=revision,
                format='zotero-reader-v1', upserts=[dict(id='NOTE0001', type='note', comment='keep', position=dict(pageIndex=0, rects=[[1, 2, 3, 4]]))], deletes=[])


@pytest.fixture
def reader_tool_client(registered_portal_tools, monkeypatch):
    from management_portal.hatg import routing
    from management_portal.web import asgi, web_isa
    kernel = web_isa.build_kernel()
    local = routing.kernel_for
    monkeypatch.setattr(routing, "kernel_for", lambda owner, **kw: kernel if owner == "web" else local(owner, required=True))
    app = Starlette(routes=[Route("/api/tools/execute", asgi.tools_api, methods=["POST"])])
    app.state.resolve_browser_session = {"test-session": "alice", "second-session": "bob"}.get
    with TestClient(app) as transport:
        yield transport
