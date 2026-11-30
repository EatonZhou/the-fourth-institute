"""Paper's authenticated browser Tool surface, including Reader replay and isolation.

:module: workflow.paper
"""
import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tests.support.paper_reader_annotations_test_support import batch, selector
from tests.support.security_http_support import session_headers
from tests.support.cross_owner_storage_test_support import owners


@pytest.fixture
def client(registered_portal_tools, monkeypatch):
    from management_portal.hatg import routing
    from management_portal.web import asgi, web_isa
    kernel = web_isa.build_kernel()
    local = routing.kernel_for
    monkeypatch.setattr(routing, "kernel_for", lambda owner, **kw: kernel if owner == "web" else local(owner, required=True))
    app = Starlette(routes=[Route("/api/tools/execute", asgi.tools_api, methods=["POST"])])
    app.state.resolve_browser_session = {"test-session": "alice", "second-session": "bob"}.get
    with TestClient(app) as transport:
        yield transport


def call(client, op, args, *, actor="alice"):
    headers = session_headers() if actor else {}
    if actor == "bob":
        headers["Cookie"] = headers["Cookie"].replace("test-session", "second-session")
    return client.post("/api/tools/execute", headers=headers, json={
        "tool": "builtin:paper", "operation": op, "arguments": args})


def test_catalog_and_page_identity(client):
    from management_portal.resources.tool_gateway import list_tools
    from management_portal.features.paper.tools import HANDLERS
    from management_portal.permission_system.scheme import repository
    found = next(t for t in list_tools("alice")["tools"] if t["tool_key"] == "builtin:paper")
    assert {c["name"] for c in found["capabilities"]} == HANDLERS.keys()
    scheme = repository.installed(repository.builtin_documents()["default"])
    assert HANDLERS.keys() <= scheme["instructions"].keys()
    r = call(client, "GetPaperApiDocs", {"input": {}})
    assert r.status_code == 200, r.text
    assert r.json()["result"]["value"]["endpoints"]
    assert call(client, "GetPaperApiDocs", {"input": {}}, actor="").status_code == 401
    assert call(client, "GetPaperDetail", {"input": {}}).status_code == 400
    assert call(client, "GetPaperChatWorkspace", {"input": {"surface": "projects"}}).status_code == 400
    assert call(client, "ListPaperResearchChats", {"input": {"actor": "bob"}}).status_code == 400
    r = call(client, "RecordPaperReaderOpen", {"input": {"paper_id": "paper_000000000001",
                                                          "expected_principal": "alice"}}, actor="bob")
    assert r.status_code == 409, r.text


def test_reader_domain_rechecks_on_replay(client, monkeypatch):
    from management_portal.features.paper import reader_service
    from management_portal.features.paper.reader_annotations import AnnotationStore, Attachment
    allowed = {"alice", "bob"}
    def resolve(actor, document):
        if actor not in allowed:
            raise PermissionError("document access revoked")
        return Attachment(**document)
    store = AnnotationStore(authenticate=lambda actor: actor, resolve_attachment=resolve)
    monkeypatch.setattr(reader_service, "production_service", lambda: store)
    def write(body):
        return call(client, "CommitPaperAnnotations", {"batch": body, "expected_principal": "alice"})
    first = write(batch())
    assert first.status_code == 200, first.text
    assert first.json()["result"] == write(batch()).json()["result"]
    assert write(batch("second")).status_code == 409
    r = call(client, "ReadPaperAnnotations", {"document": selector(), "expected_principal": "bob"}, actor="bob")
    assert r.json()["result"]["annotations"] == []
    r = call(client, "ReadPaperAnnotations", {"document": selector(), "expected_principal": "alice"}, actor="bob")
    assert r.status_code == 409
    allowed.remove("alice")
    assert write(batch()).status_code == 403


def test_translation_binding_budget_and_operation_replay(client, monkeypatch):
    from management_portal.features.paper import translation_service
    from management_portal.web.page_api_auth import authorize
    from tests.support.paper_translation_service_test_support import FakeExecution, FakeGoogle, request
    google = FakeGoogle()
    def document_access(context, document):
        assert authorize(context) == "alice"
        assert document == request()["document"]
    svc = translation_service.ReaderTranslationService(authenticate=authorize, authorize_document=document_access,
        configuration=lambda _: {}, execution=FakeExecution(), google=google)
    monkeypatch.setattr(translation_service, "production_service", lambda: svc)
    data = {"expected_principal": "alice", "request": {**request("google"), "operation_id": "test-op"}}
    first = call(client, "RequestPaperReaderTranslation", data)
    assert first.status_code == 200, first.text
    task = first.json()["result"]
    assert task["status"] == "succeeded" and task["provider"] == "google"
    again = call(client, "RequestPaperReaderTranslation", data)
    assert again.json()["result"]["task_id"] == task["task_id"] and google.calls == 1
    poll = {"task_id": task["task_id"], "expected_principal": "alice"}
    assert call(client, "GetPaperReaderTranslation", poll).json()["result"]["text"] == task["text"]
    assert call(client, "GetPaperReaderTranslation", poll, actor="bob").status_code == 409
    large = {**data, "request": {**data["request"], "text": "纸" * 12000}}
    assert call(client, "RequestPaperReaderTranslation", large).status_code == 413
    assert google.calls == 1


def test_reader_open_minimal_and_missing_file(client, monkeypatch, tmp_path):
    from management_portal.features.paper import reader_service
    source = tmp_path / "original.pdf"
    source.write_bytes(b"%PDF-1.4\n% synthetic reader test\n%%EOF\n")
    def access(actor, paper):
        if actor != "alice":
            raise PermissionError("denied")
        if paper != "paper_fixture":
            raise KeyError(paper)
    svc = reader_service.ReaderService(locate=lambda paper: (tmp_path, source), authorize=access, deleted=lambda p: False)
    monkeypatch.setattr(reader_service, "production_service", lambda: svc)
    def open_document(actor, paper):
        return call(client, "OpenPaperReader", {"expected_principal": actor, "paper_id": paper}, actor=actor)
    r = open_document("alice", "paper_fixture")
    assert r.status_code == 200, r.text
    document = r.json()["result"]
    assert document["principal"] == "alice" and document["document"]["attachment_version"]
    assert "annotations" not in document
    assert open_document("bob", "paper_fixture").status_code == 403
    assert open_document("alice", "paper_missing").status_code == 404
    assert open_document("alice", "x" * (256 * 1024)).status_code == 413
    too_large = {"expected_principal": "alice", "batch": {"upserts": ["x" * (256 * 1024)]}}
    assert call(client, "CommitPaperAnnotations", too_large).status_code == 413


def test_paper_research_slot_and_workspace(client, owners, monkeypatch):
    from tests.support.paper_research_deleted_test_support import ACTOR, prepare
    prepare(owners, monkeypatch)
    client.app.state.resolve_browser_session = {"test-session": ACTOR, "second-session": "bob"}.get
    def invoke(op, data):
        r = call(client, op, {"input": data})
        assert r.status_code == 200, r.text
        return r.json()["result"]["value"]
    create = {"expected_principal": ACTOR, "operation_id": "research-one", "title": "Reading"}
    slot = invoke("CreatePaperResearchChat", create)
    assert invoke("CreatePaperResearchChat", create)["slot_id"] == slot["slot_id"]
    assert invoke("ListPaperResearchChats", {})["selected"]["slot_id"] == slot["slot_id"]
    selected = invoke("SelectPaperResearchChat", {"expected_principal": ACTOR, "slot_id": slot["slot_id"]})
    key = "research:" + selected["slot_id"]
    args = {"surface": "paper", "workspace_key": key}
    preview = invoke("PreparePaperChatWorkspace", {**args, "message": "Reading", "read_only": True,
                                                   "context": {"expected_principal": ACTOR}})
    assert preview["resident_id"] == slot["resident_id"]
    assert preview["session"]["workspace_key"] == key
    # A research slot needs its guarded prepare context. A plain session read cannot supply it.
    assert call(client, "GetPaperChatWorkspace", {"input": args}).status_code == 403
    assert call(client, "CreatePaperResearchChat", {"input": create}, actor="bob").status_code == 403
