"""Native Web and Resource instruction bindings used by the signed-in browser."""
from types import SimpleNamespace

import pytest

from management_common.portal.database import portal_database
from management_portal.hatg.catalog.native_views import DECLARATIONS as CORE_PAGES
from management_portal.workbench.page_instructions import DECLARATIONS as WORKBENCH_PAGES
from management_portal.features.home_report.explanation_instructions import DECLARATIONS as REPORT_PAGES
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.hatg.kernel import InstructionKernel
from management_portal.hatg import page_admission, socket_rpc, socket_server
from management_portal.hatg.store import ExecutionStore
from management_portal.resources import isa as resource_isa
from management_portal.web import http_auth, web_isa


DECLARATIONS = (*CORE_PAGES, *WORKBENCH_PAGES, *REPORT_PAGES)


def login_request(username):
    req = SimpleNamespace(headers={"Cookie": f"{http_auth._SESSION_COOKIE}=test-cookie"})
    http_auth.bind_request_identity(req, lambda token: username if token == "test-cookie" else None)
    return req


def session_call(kernel, call, ctx):
    admission = http_auth.verify_page_admission(login_request(ctx.caller), ctx.caller, ctx.entry, call, "session")
    with page_admission.bind(admission):
        return kernel.execute(call, ctx)


def test_catalog_has_a_real_declared_owner():
    web = web_isa.binding().handlers
    for decl in DECLARATIONS:
        assert decl.name in (resource_isa.HANDLERS if decl.owner == "resource" else web)


def test_actor_scoped_page_roundtrip_and_revocation(monkeypatch):
    store = ExecutionStore(portal_database(schema="web_instructions"))
    store.install()
    kernel = InstructionKernel(web_isa.binding(), store=store, catalog={d.name: d for d in DECLARATIONS})
    session = InstructionContext("alice", "web")
    bob = InstructionContext("bob", "web")
    principal = InstructionContext("alice", "cli")

    def execute(name, args, ctx=session, key=""):
        call = InstructionCall(name, args, idempotency_key=key)
        if ctx.entry == "web":
            return session_call(kernel, call, ctx)
        return kernel.execute(call, ctx)

    args = {"namespace": "g5.page", "key": "one", "value": {"color": "red"}}
    put = execute("PutUIAssociation", args, key="same-write")
    assert put.status == "committed", put.error
    replay = execute("PutUIAssociation", args, key="same-write")
    assert replay.replayed and replay.result == put.result
    assert execute("ListUIAssociations", {"namespace": "g5.page"}, bob).result["items"] == []
    assert execute("ListUIAssociations", {"namespace": "g5.page"}, session).result["items"][0]["value"] == args["value"]
    assert execute("PutUIAssociation", {**args, "namespace": "paper.conversations"}, key="reserved").error["code"] == "instruction.forbidden"
    assert execute("PutUIAssociation", args, InstructionContext("alice", "cli"), key="same-write").error["code"] == "instruction.forbidden"
    assert execute("GetPrincipalBackpack", {"principal": "alice"}, principal).error["code"] == "instruction.forbidden"
    assert execute("PutUIAssociation", {**args, "actor": "bob"}).error["code"] == "instruction.invalid_arguments"


def test_resource_owner_preserves_query_filters_and_actor(monkeypatch):
    calls = []
    class Catalog:
        def query(self, **kwargs):
            calls.append(kwargs)
            return {"resources": [{"resource_id": "fixture"}], "total": 1}

    monkeypatch.setattr(resource_isa, "_service", Catalog)
    from management_portal.hatg.kernel import OwnerBinding
    kernel = InstructionKernel(OwnerBinding(owner="resource", handlers=resource_isa.HANDLERS), store=None,
                               catalog={d.name: d for d in DECLARATIONS})
    args = {"resource_types": ["article"], "projects": ["project_one"], "include_attributes": True, "limit": 5}
    response = session_call(kernel, InstructionCall("QueryResourceCatalog", args), InstructionContext("alice", "web"))
    assert response.result == {"resources": [{"resource_id": "fixture"}], "total": 1}
    assert calls == [{"actor": "alice", **args}]


def test_refresh_index_forwards_selected_adapters(monkeypatch):
    calls = []
    def refresh(**options):
        calls.append(options)
        return {"status": "accepted"}

    monkeypatch.setattr(resource_isa, "_service", lambda: SimpleNamespace(refresh=refresh))
    from management_portal.hatg.kernel import OwnerBinding
    kernel = InstructionKernel(OwnerBinding(owner="resource", handlers=resource_isa.HANDLERS),
                               catalog={d.name: d for d in DECLARATIONS}, store=ExecutionStore(portal_database(schema="web_instructions")))
    context = InstructionContext("alice", "web")
    for index, arguments in enumerate(({"adapters": ["resource_registry"], "wait": True, "timeout": 45},
                                       {}, {"adapters": [""]})):
        call = InstructionCall("RefreshResourceIndex", arguments, idempotency_key=f"refresh-{index}")
        result = session_call(kernel, call, context)
        if index < 2:
            assert result.status == "committed", result.error
        else:
            assert result.error["code"] == "instruction.invalid_arguments"
    assert calls == [{"adapters": ["resource_registry"], "path": "", "wait": True, "timeout": 45},
                     {"adapters": [], "path": "", "wait": False, "timeout": 180}]


def test_workbench_panel_uses_authenticated_actor_and_installed_owner(monkeypatch):
    from types import SimpleNamespace
    from management_portal.workbench import native_page_isa as native_workbench_isa
    from management_portal.workbench import http

    calls = []
    def state(app_id, actor, *, panel):
        calls.append((app_id, actor, panel))
        return {"selected": "recent"}

    kernel = InstructionKernel(web_isa.binding(), store=None, catalog={d.name: d for d in DECLARATIONS})
    ctx = InstructionContext("alice", "web")
    call = InstructionCall("GetWorkbenchPanelState", {"workbench_id": "app_one", "panel": "home"})
    monkeypatch.setattr(native_workbench_isa, "contribution", lambda name: None)
    assert session_call(kernel, call, ctx).error["code"] == "instruction.not_found"
    monkeypatch.setattr(native_workbench_isa, "contribution", lambda name: True)
    monkeypatch.setattr(http, "get_service", lambda: SimpleNamespace(store=SimpleNamespace(state=state)))
    assert session_call(kernel, call, ctx).result == {"selected": "recent"}
    assert calls == [("app_one", "alice", "home")]


def test_web_entry_requires_verified_page_principal(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from management_portal.web import asgi

    class Request:
        headers = {}
        async def json(self):
            return {"instruction": "GetPortalPreferences", "arguments": {}}

    monkeypatch.setattr(asgi, "_http_request", lambda request: SimpleNamespace())
    monkeypatch.setattr(asgi.http_auth, "_get_agent_api_auth", lambda request: {"type": "user", "id": "other"})
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("alice", "cli"))
    result = asyncio.run(asgi.instruction_execute(Request()))
    assert result.status_code == 403


def test_preference_write_read_and_same_origin_at_the_browser_entry(monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace
    from management_portal.hatg import routing
    from management_portal.identity.presentation_store import PortalUIStateStore
    from management_portal.web import asgi, http_documents, http_responses

    store = ExecutionStore(portal_database(schema="web_instructions"))
    store.install()
    kernel = InstructionKernel(web_isa.binding(), store=store, catalog={d.name: d for d in DECLARATIONS})
    monkeypatch.setattr(routing, "execute", lambda call, context, scope: kernel.execute(call, context))
    monkeypatch.setattr(asgi, "_http_request", lambda request: request)
    monkeypatch.setattr(asgi.http_auth, "_get_session_username", lambda request: "alice")
    monkeypatch.setattr(asgi, "_same_origin", lambda request: request.local)

    class Request:
        headers = {}
        local = True
        app = SimpleNamespace(state=SimpleNamespace())
        async def json(self):
            return self.body

    request = Request()
    request.body = {"instruction": "UpdatePortalPreferences",
                    "arguments": {"preferences": {"onboarding": {"welcome_dismissed": True},
                                                  "appearance": {"language": "zh-CN"}}},
                    "idempotency_key": "native-page-prefs"}
    request.local = False
    assert asyncio.run(asgi.instruction_execute(request)).status_code == 403
    request.local = True
    saved = asyncio.run(asgi.instruction_execute(request))
    assert saved.status_code == 200, saved.body
    assert json.loads(saved.body)["result"]["preferences"]["onboarding"]["welcome_dismissed"] is True
    associations = PortalUIStateStore()
    first = associations.get("alice", "portal.preferences", "current")
    assert first["updated_at"]
    assert first["value"]["appearance"]["language"] == "zh-CN"
    request.body = {"instruction": "UpdatePortalPreferences",
                    "arguments": {"preferences": {"appearance": {"motion": "reduced"}}},
                    "idempotency_key": "native-page-motion"}
    assert asyncio.run(asgi.instruction_execute(request)).status_code == 200
    request.body = {"instruction": "UpdatePortalPreferences",
                    "arguments": {"preferences": {"appearance": {"language": "en"}}},
                    "idempotency_key": "native-page-language"}
    switched = asyncio.run(asgi.instruction_execute(request))
    assert switched.status_code == 200, switched.body
    assert associations.get("alice", "portal.preferences", "current")["updated_at"] != first["updated_at"]
    assert associations.get("bob", "portal.preferences", "current") is None
    request.body = {"instruction": "GetPortalPreferences", "arguments": {}}
    received = asyncio.run(asgi.instruction_execute(request))
    preferences = json.loads(received.body)["result"]["preferences"]
    assert preferences["appearance"]["language"] == "en"
    assert preferences["appearance"]["motion"] == "reduced"
    assert preferences["onboarding"]["welcome_dismissed"] is True

    monkeypatch.setattr(http_responses, "_serve_payload", lambda handler, status, data, *args, **kwargs: data)
    document = http_documents._serve_bytes(login_request("alice"), 200, b"<html><head></head></html>", "text/html")
    assert b'window.__PORTAL_LANGUAGE__="en";' in document


@pytest.mark.parametrize("session_user,expected", [(None, 403), ("other", 403), ("alice", 200)])
def test_session_declaration_requires_matching_browser_login(monkeypatch, session_user, expected):
    import asyncio
    from management_portal.hatg import routing
    from management_portal.web import asgi

    call = InstructionCall("GetPrincipalBackpack", {"principal": "alice"})
    request = login_request(session_user)
    request.headers["Authorization"] = "Bearer fixture"
    request.app = SimpleNamespace(state=SimpleNamespace())

    async def body():
        return call.to_payload()

    request.json = body
    monkeypatch.setattr(asgi, "_http_request", lambda req: req)
    # A generic human credential can be classified as Web by the upstream entry.
    monkeypatch.setattr(http_auth, "_get_agent_api_auth", lambda req, **kw: {"type": "human", "id": "alice"})
    monkeypatch.setattr(asgi, "_same_origin", lambda req: True)
    from management_portal.hatg.kernel import OwnerBinding
    kernel = InstructionKernel(OwnerBinding(owner="web", handlers={call.instruction: lambda inv: {"user": inv.caller}}),
                               store=None, catalog={d.name: d for d in DECLARATIONS if d.name == call.instruction})
    monkeypatch.setattr(routing, "execute", lambda parsed, ctx, scope: kernel.execute(parsed, ctx))
    assert asyncio.run(asgi.instruction_execute(request)).status_code == expected


def test_session_admission_is_scoped_and_never_round_trips():
    from management_portal.hatg.contracts import InstructionError
    ctx = InstructionContext("alice", "web")
    call = InstructionCall("GetPrincipalBackpack", {"principal": "alice"})
    decl = next(d for d in DECLARATIONS if d.name == call.instruction)
    admission = http_auth.verify_page_admission(login_request("alice"), ctx.caller, ctx.entry, call, "session")
    with page_admission.bind(admission):
        page_admission.require(decl, call, ctx)
        with pytest.raises(InstructionError):
            page_admission.require(decl, InstructionCall(call.instruction, call.arguments), ctx)
        with pytest.raises(InstructionError):
            page_admission.require(decl, call, InstructionContext("bob", "web"))
        params = socket_rpc.request_params(call, ctx)
    assert params["context"] == {"caller": "alice", "entry": "web"}
    with pytest.raises(InstructionError):
        page_admission.require(decl, call, InstructionContext.from_payload(params["context"]))
    for context in (params["context"], dict(params["context"], page_access="session")):
        replies = []
        socket_server.serve({**params, "context": context}, "request", replies.append, owner="web", verified_caller="alice")
        assert replies[0]["error"]["code"] == "instruction.forbidden"


def test_resource_rpc_checks_principal_again_and_does_not_grant_session(monkeypatch):
    from management_portal.hatg import routing
    from management_portal.hatg.kernel import OwnerBinding
    from management_portal import society_service

    actor = "resident_aaaaaaaaaaaa"
    member = "lineage_bbbbbbbbbbbb"
    def check(lineage_id, resident_id):
        if (lineage_id, resident_id) != (member, actor):
            raise PermissionError("inactive")

    monkeypatch.setattr(society_service, "get_society_service", lambda: SimpleNamespace(
        lineage=SimpleNamespace(authorize_lineage_resident_principal=check)))
    call = InstructionCall("QueryResourceCatalog", {"q": "a"})
    ctx = InstructionContext(actor, "cli")
    checked = {"type": "agent", "id": actor, "lineage_id": member}
    monkeypatch.setattr(http_auth, "_get_agent_api_auth", lambda req: checked)
    gate = http_auth.verify_page_admission(SimpleNamespace(), actor, "cli", call, "principal")
    with page_admission.bind(gate):
        params = socket_rpc.request_params(call, ctx)
    kernel = InstructionKernel(OwnerBinding(owner="resource", handlers={
        call.instruction: lambda inv: {"resources": [], "total": 0}}), store=None,
        catalog={d.name: d for d in DECLARATIONS if d.name == call.instruction})
    monkeypatch.setattr(routing, "kernel_for", lambda owner, required=False: kernel)
    def receive(payload, authenticated):
        replies = []
        socket_server.serve(payload, "id", replies.append, owner="resource", verified_caller=authenticated)
        return replies[0]
    assert receive(params, actor)["result"]["status"] == "committed"
    assert receive(params, "other")["error"]["code"] == "instruction.forbidden"
    assert receive(dict(params, page_principal_lineage=""), actor)["error"]["code"] == "instruction.forbidden"


def test_valid_personal_token_cannot_replace_signed_session_on_same_key(tmp_path, monkeypatch):
    import hashlib
    import secrets
    from management_portal.hatg.contracts import InstructionError
    from management_portal.identity.portal_session_auth import PortalSessionAuthority
    from management_portal.permission_system.access.portal_access_control import PortalAccessStore, PortalCredentialStore
    from management_portal.permission_system.access.user_enrollment import UserEnrollment
    from management_portal.web import web_accounts

    actor = "fixture-user"
    access = PortalAccessStore()
    access.upsert_user(actor, actor=actor)
    enrollment = UserEnrollment(access, PortalCredentialStore())
    token = "dbu_" + secrets.token_urlsafe(32)
    enrollment.create_token(actor, hashlib.sha256(token.encode()).hexdigest())
    key = tmp_path / "browser-signing-key"
    key.write_bytes(secrets.token_bytes(32))
    authority = PortalSessionAuthority(key, access_store=access)
    cookie = authority.issue(actor, max_age=3600)
    monkeypatch.setattr(web_accounts, "_USER_ENROLLMENT", enrollment)
    monkeypatch.setattr(web_accounts, "_PORTAL_ACCESS", access)
    monkeypatch.setattr(web_accounts, "_verify_session_token", authority.verify)
    monkeypatch.setattr(web_accounts, "_allowed_users", lambda: set())

    def request(cookie_value=None):
        headers = {"Authorization": "Bearer " + token}
        if cookie_value:
            headers["Cookie"] = f"{http_auth._SESSION_COOKIE}={cookie_value}"
        return SimpleNamespace(headers=headers)

    call = InstructionCall("SaveKnowledgeDetail", {"kb_id": "fixture", "text": "ok"}, idempotency_key="same")
    ctx = InstructionContext(actor, "web")
    from management_portal.hatg.kernel import OwnerBinding
    writes = []
    def save(inv):
        writes.append(inv.caller)
        return {"text": "ok"}
    store = ExecutionStore(portal_database(schema="web_instructions"))
    store.install()
    kernel = InstructionKernel(OwnerBinding(owner="web", handlers={call.instruction: save}), store=store,
                               catalog={d.name: d for d in DECLARATIONS if d.name == call.instruction})
    gate = http_auth.verify_page_admission(request(cookie), actor, "web", call, "session")
    with page_admission.bind(gate):
        assert kernel.execute(call, ctx).status == "committed"
        assert kernel.execute(call, ctx).replayed
    assert http_auth._get_agent_api_auth(request(), scope="instructions")["id"] == actor
    for invalid in (request(), request("expired-cookie")):
        with pytest.raises(InstructionError, match="页面身份"):
            http_auth.verify_page_admission(invalid, actor, "web", call, "session")
        principal = http_auth.verify_page_admission(invalid, actor, "web", call, "principal")
        with page_admission.bind(principal):
            denied = kernel.execute(call, ctx)
            assert not denied.replayed and denied.error["code"] == "instruction.forbidden"
    assert writes == [actor]


def test_native_initialization_setup_failure_releases_key_and_success_keeps_owner_reference(monkeypatch):
    from management_portal.workbench import http, native_page_isa

    store = ExecutionStore(portal_database(schema="web_instructions"))
    store.install()
    kernel = InstructionKernel(web_isa.binding(), store=store, authorize=lambda *a: None,
                               catalog={d.name: d for d in DECLARATIONS})
    ctx = InstructionContext("alice", "web")
    call = InstructionCall("InitializeNativeWorkbench", {"name": "development"}, "initialize-with-lost-response")
    def unavailable():
        raise ImportError("owner unavailable")
    monkeypatch.setattr(http, "get_service", unavailable)
    failed = session_call(kernel, call, ctx)
    assert failed.error["commit_state"] == "not_committed" and failed.error["retryable"], failed.error
    assert store.get(failed.instruction_id) is None
    app_id = "workbench_111111111111"
    monkeypatch.setattr(http, "get_service", lambda: SimpleNamespace(initialize=lambda name, actor: {"workbench_id": app_id}))
    original = native_page_isa.workbench
    def lose_response(inv):
        original(inv)
        raise RuntimeError("owner response lost")
    kernel.binding.handlers[call.instruction] = lose_response
    first = session_call(kernel, call, ctx)
    assert first.error["commit_state"] == "unknown", first.error
    found = kernel.execution_record_for_request(call.instruction, call.idempotency_key, ctx)
    assert found["references"] == {"workbench_id": app_id} and found["status"] == "committed"
