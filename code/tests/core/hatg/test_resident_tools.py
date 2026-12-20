"""Tool calls by page, Worker and script share an owner kernel and business permissions.

:module: execution.harness
:importance: P1
"""

from tests.support.isa_test_support import installed_instruction_store
import io
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from management_portal.web import asgi; from management_portal.resources import tool_gateway as tools
from management_portal.execution.resident import capability_assembly as assembly; from management_portal.execution import resident_tools
from management_portal.execution.resident.tool_mounts import mount_record
from management_portal.execution.resident.tool_settings_projection import validate_selected_tools
from management_portal.hatg import routing
from management_portal.hatg.catalog import declaration, instruction_catalog
from management_portal.hatg.contracts import InstructionCall, InstructionContext, InstructionError
from management_portal.hatg.kernel import InstructionKernel, OwnerBinding, now_iso
from management_portal.resources import tool_store
from tests.support.resident_capability_assembly_test_support import Context, invocation


MODULE = "builtin:telepus"
OP = "BindTelepusContact"
ARGS = {"user_id": "alice", "id_token": "12345"}
CALL = {"tool": MODULE, "operation": OP, "arguments": ARGS}
WEB = InstructionContext("alice", "web")


@pytest.fixture
def operation(monkeypatch, registered_portal_tools):
    from management_common.portal.database import portal_database

    writes, checks, recovered = [], [], []
    def handle(inv):
        writes.append((inv.caller, inv.argument("user_id")))
        return {"contact": {"name": inv.argument("user_id")}}

    def authorize(decl, args, ctx):
        checks.append((decl.name, ctx.caller))
        if ctx.caller == "denied":
            raise PermissionError("business permission denied")

    binding = OwnerBinding("web", handlers={OP: handle}, version_of=lambda inv, obj: 7,
                           recover_projections=lambda failures, inv: recovered.append((inv.name, failures)))
    kernel = InstructionKernel(binding, catalog={OP: declaration(OP, scope="tool")}, authorize=authorize,
                               store=installed_instruction_store(portal_database(schema="tool_call_test")))
    def local(owner):
        assert owner == "web"
        return kernel
    monkeypatch.setattr(routing, "kernel_for", local)
    return SimpleNamespace(kernel=kernel, writes=writes, checks=checks, recovered=recovered)


@pytest.fixture
def alias(registered_portal_tools):
    return tool_store.register_tool({"name": "contacts", "title": "Contacts", "usage": "Manage contacts",
        "description": "Manage Telepus contacts", "mount": {"type": "builtin", "name": "telepus"}},
        resource_id="tool_0123456789ab", actor="alice")


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("alice", "web"))
    monkeypatch.setattr(asgi, "_same_origin", lambda request: True)
    with TestClient(Starlette(routes=[
        Route("/api/tools", asgi.tools_api, methods=["GET"]),
        Route("/api/tools/execute", asgi.tools_api, methods=["POST"])])) as client:
        yield client


def test_owner_kernel_reuses_authorization_idempotency_and_cas(operation, registered_portal_tools):
    payload = {**CALL, "idempotency_key": "once", "expected_version": 7}
    first = tools.execute(payload, WEB)
    replay = tools.execute({**payload, "tool": registered_portal_tools[MODULE]["resource_id"]}, WEB)
    assert first["status"] == replay["status"] == "committed", (first, replay)
    assert replay["replayed"] and replay["call_id"] == first["call_id"]
    assert first["result"] == replay["result"]
    assert operation.checks == [(OP, "alice"), (OP, "alice")]
    assert tools.execute(CALL | {"expected_version": 8}, WEB)["error"]["code"] == "instruction.version_conflict"
    assert tools.execute(payload, InstructionContext("denied", "web"))["error"]["code"] == "instruction.forbidden"
    assert operation.writes == [("alice", "alice")]


def test_web_api_validates_shape(client, operation):
    assert client.post("/api/tools/execute", json=CALL).status_code == 200
    for body in ([], {"tool": []}, {"operation": OP}, CALL | {"schema": "invalid"}, CALL | {"caller": "bob"}):
        response = client.post("/api/tools/execute", json=body)
        assert response.status_code == 400
        assert set(response.json()) == {"call_id", "status", "error", "replayed"}
        assert response.json()["error"]["code"] == "instruction.invalid_arguments"
    assert len(operation.writes) == 1


def test_arguments_and_caller_cannot_be_injected(operation):
    for patch in ({"arguments": ARGS | {"caller": "alice"}}, {"caller": "alice"}, {"arguments": []}):
        assert tools.execute(CALL | patch, WEB)["error"]["code"] == "instruction.invalid_arguments"
    assert operation.writes == []


def test_tool_call_uses_business_permission_without_selection_read(operation):
    resident = InstructionContext("resident_123456789abc", "harness")
    assert tools.execute(CALL, resident)["status"] == "committed"
    assert tools.execute(CALL, InstructionContext("denied", "harness"))["error"]["code"] == "instruction.forbidden"
    assert operation.checks == [(OP, resident.caller), (OP, "denied")]
    assert operation.writes == [(resident.caller, "alice")]


def test_actual_catalog_and_permission_union():
    from management_portal.permission_system.scheme.compiler import declared_decisions

    from management_portal.features.paper.tool_declarations import DECLARATIONS as paper_tools

    capabilities = instruction_catalog(scope="tool")
    modules = {module: {name for name, item in capabilities.items() if item.tool == module}
               for module in ("paper", "pulse", "telepus")}
    assert modules["paper"] == {item.name for item in paper_tools}
    assert {"ExportPaperBibtex", "GetPaperTranslationBinding", "OpenPaperReader",
            "CommitPaperAnnotations", "StartPaperCollection", "GetPaperReviewStatus"} <= modules["paper"]
    assert "RegisterPaper" in instruction_catalog()
    assert {"CreatePaperArchive", "CreatePaperArchiveFolder", "ListPaperArchives",
            "GetPaperArchiveTree", "PlacePaperInArchive", "SetPaperFavorite"} <= modules["paper"]
    assert modules["pulse"] == {"GetPulse", "PublishPulseItem", "UnpublishPulseItem"}
    assert len(modules["telepus"]) == 10
    assert instruction_catalog().keys().isdisjoint(capabilities)
    decisions = declared_decisions()
    assert all(decisions[name] == decl.decides for name, decl in capabilities.items())


def test_unconfigured_resident_does_not_discover_tools(monkeypatch):
    monkeypatch.setattr(resident_tools, "rpc", lambda *a, **kw: pytest.fail("unexpected discovery"))
    assert assembly.prepare(invocation(), Context()).harness_tools == ()


def test_named_mount_selection_change_and_replay(alias, operation, client, monkeypatch):
    rid = alias["resource_id"]
    discovered = next(t for t in client.get("/api/tools").json()["tools"] if t["resource_id"] == rid)
    assert discovered["name"] == "contacts"
    assert OP in {item["name"] for item in discovered["capabilities"]}
    selected = [{"ref": rid, "capabilities": [OP]}]
    validate_selected_tools(selected, [])
    before, context = invocation(selections=selected), Context()
    mounted, = assembly.prepare(before, context).harness_tools
    assert (mounted.name, mounted.capability_ref) == ("contacts__" + OP, rid)

    def rpc(method, params, *, caller):
        assert method == "tools.execute" and params["call"]["tool"] == rid
        assert params["execution_id"] == before.request.execution_id
        return tools.execute(params["call"], InstructionContext(caller, "harness", execution_id=params["execution_id"]))
    monkeypatch.setattr(resident_tools, "rpc", rpc)
    model_call = {"arguments": ARGS, "idempotency_key": "named-mount", "expected_version": 7}
    first = json.loads(mounted.handler(model_call))
    assert first["status"] == "committed", first
    before.request.runtime_options["runtime_settings"]["capability_config"]["tools"].clear()
    assert assembly.prepare(before, Context()).harness_tools == ()
    replay = json.loads(mounted.handler(model_call))
    assert replay["replayed"] and first["call_id"] == replay["call_id"]
    assert replay["result"] == first["result"]
    assert operation.writes == [(before.request.metadata["resident_id"], "alice")]
    assert context.plans[0]["tool_dependencies"][rid][OP]["tool"] == "telepus"


def test_recovery_freezes_named_function_contract(alias, monkeypatch):
    monkeypatch.setattr(assembly, "_current_tool_selections", lambda resident_id: [])
    rid = alias["resource_id"]
    before = invocation(selections=[{"ref": rid, "capabilities": [OP]}])
    context = Context()
    assembly.prepare(before, context)
    tool_store.update_tool(rid, {"name": "directory"}, actor="alice")
    resumed = replace(before, recovery_checkpoint={"capability_assembly": context.plans[0]})
    recovery = Context()
    assert not assembly.prepare(resumed, recovery).harness_tools
    assert any(o.get("operation") == OP and o["reason"] == "recovery_tool_changed"
               for o in recovery.plans[0]["observations"])
    assert assembly.prepare(before, Context()).harness_tools[0].name == "directory__" + OP


def test_required_unsupported_or_missing_records_reason(alias):
    rid = alias["resource_id"]
    for caps, support, reason in (([OP], frozenset(), "provider_tools_unsupported"),
                                 (["GetPulse"], frozenset({"portal_tools"}), "tool_missing"),
                                 ([], frozenset({"portal_tools"}), "unselected")):
        before = invocation(selections=[{"ref": rid, "capabilities": caps, "required": True}],
                            harness_capabilities=support)
        context = Context()
        assert not assembly.prepare(before, context).harness_tools
        assert context.plans[0]["observations"][0]["reason"] == reason
        assert len(context.plans[0]["tool_definitions"][rid]) == 64


def test_fixed_session_records_pending_required_mount(alias):
    before = invocation(selections=[{"ref": alias["resource_id"], "capabilities": [OP], "required": True}])
    before = replace(before, request=replace(before.request, provider="codex"))
    result = assembly.prepare(before, Context())
    assert result.session is before.session
    assert result.request.runtime_options["resident_assembly"]["tools"][0]["application"] == "pending_session"


def test_web_api_authentication_origin_and_schema(monkeypatch, client):
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("", ""))
    assert client.get("/api/tools").status_code == 401
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("alice", "web"))
    monkeypatch.setattr(asgi, "_same_origin", lambda request: False)
    assert client.post("/api/tools/execute", json=CALL).status_code == 403


def test_signed_rpc_uses_authenticated_actor_and_rejects_tampering(monkeypatch):
    from management_common.rpc_auth import RpcAuthenticator, sign_rpc_auth
    from management_portal.web.web_instruction_server import _Handler
    key = b"test-signing-key-32-bytes-long!!!!"
    authenticator = RpcAuthenticator(Path("unused"), key=key)
    execute = Mock(return_value={"status": "committed"})
    monkeypatch.setattr(tools, "execute", execute)
    params = {"call": CALL, "execution_id": "execution_test"}
    actor, method = "resident_123456789abc", "tools.execute"
    def request(delivered):
        handler = object.__new__(_Handler)
        handler.server = SimpleNamespace(rpc_auth=authenticator)
        handler.rfile = io.BytesIO(json.dumps({"id": "r", "method": method, "params": delivered,
            "auth": sign_rpc_auth(key, method, params, actor=actor)}).encode() + b"\n")
        handler.wfile = io.BytesIO()
        handler.handle()
        return json.loads(handler.wfile.getvalue())
    assert request(params)["ok"]
    assert execute.call_args.args[1].caller == actor
    assert not request({**params, "execution_id": "different"})["ok"]
    assert execute.call_count == 1


@pytest.mark.parametrize("required", [False, True])
def test_catalog_failure_is_observed(alias, monkeypatch, required):
    monkeypatch.setattr(tool_store, "get_tools", Mock(side_effect=ConnectionError("unavailable")))
    before = invocation(selections=[{"ref": alias["resource_id"], "capabilities": [OP], "required": required}])
    context = Context()
    assert assembly.prepare(before, context).harness_tools == ()
    assert context.plans[0]["observations"][0]["reason"] == "tool_unavailable"


def test_scope_restricts_instruction_and_tool_entries(operation):
    call = InstructionCall(OP, ARGS)
    denied = routing.execute(call, WEB)
    assert denied.error["code"] == "instruction.unknown" and MODULE in denied.error["message"]
    for patch in ({"operation": "GetResourceType"}, {"tool": "builtin:paper"}, {"tool": "tool_ffffffffffff"}):
        assert tools.execute(CALL | patch, WEB)["error"]["code"] == "instruction.unknown"
    assert routing.execute(call, WEB, scope="script").status == "committed"
    assert operation.writes == [("alice", "alice")]


def test_fingerprint_uses_injected_parameter_contract():
    from management_portal.hatg.store import fingerprint
    from management_portal.hatg.declarations import P
    decl = declaration(OP, scope="tool")
    decl = replace(decl, parameters=(*decl.parameters, P("optional"), P("value", "any")))
    plain = InstructionCall(OP, ARGS)
    assert fingerprint(plain, decl) == fingerprint(InstructionCall(OP, ARGS | {"optional": None}), decl)
    assert fingerprint(plain, decl) != fingerprint(InstructionCall(OP, ARGS | {"value": None}), decl)


def test_model_tool_exposes_call_controls_without_mixing_business_arguments(alias, monkeypatch):
    monkeypatch.setattr(resident_tools, "current_tool_call_id", lambda: "same-model-call")
    remote = Mock(return_value={"status": "committed"})
    monkeypatch.setattr(resident_tools, "rpc", remote)
    attached, _, _ = resident_tools.materialize(alias, [OP], caller=WEB.caller, execution_id="exec_test")
    mounted, = attached
    assert mounted.input_schema["properties"]["arguments"] == declaration(OP, scope="tool").schema()["input_schema"]
    mounted.handler({"arguments": ARGS, "expected_version": 7})
    call = remote.call_args.args[1]["call"]
    assert call == {**CALL, "tool": alias["resource_id"], "expected_version": 7, "idempotency_key": "tool:same-model-call"}
    mounted.handler({"arguments": ARGS, "idempotency_key": "business-key"})
    assert remote.call_args.args[1]["call"]["idempotency_key"] == "business-key"
    with pytest.raises(ValueError):
        mounted.handler({"arguments": {}, "caller": "someone_else"})


def test_owner_maintenance_recovers_tool_projection(operation):
    receipt = tools.execute(CALL, WEB)
    kernel = operation.kernel
    failures = [{"projection": "test_projection", "object_id": "contact_1"}]
    kernel.store.finish(receipt["call_id"], status="failed", now=now_iso(),
        result=receipt["result"], error={"code": "instruction.projection_pending",
        "message": "retry", "commit_state": "committed", "details": {"projection_failures": failures}})
    assert kernel.maintain()["projections"] == 1
    assert operation.recovered == [(OP, failures)]
    assert kernel.store.get(receipt["call_id"])["status"] == "committed"
    assert operation.writes == [("alice", "alice")]


def test_permission_queries_and_discovery_only_load_tool_declarations(monkeypatch, registered_portal_tools):
    from management_portal.hatg import catalog
    from management_portal.tools import tool_contracts as contracts
    from management_portal.features import registry as portal_features; from management_portal.permission_system.access import portal_access_control
    from management_portal.permission_system import schemes
    from management_portal.permission_system.par import PARPermissions
    from management_portal.permission_system.scheme import repository

    original_load = portal_features._load
    forbidden = {feature.contributions["tools.handlers"] for feature in portal_features.FEATURES
                 if "tools.handlers" in feature.contributions}

    def declarations_only(reference):
        assert reference not in forbidden, reference
        return original_load(reference)

    monkeypatch.setattr(portal_features, "_load", declarations_only)
    portal_features.contributions.cache_clear()
    catalog.instruction_catalog.cache_clear()
    catalog._catalog.cache_clear()
    try:
        owner = repository.Schemes(store=None)
        default = owner.compiled("default")
        custom = owner.compile({**owner.get("default")["rules"], "scheme_id": "local_tools"})
        listed = {cap["name"] for module in tools.list_tools("alice")["tools"] for cap in module["capabilities"]}
        tool_names = {name for name, item in catalog.instruction_catalog(scope="script").items()
                      if item.surface == "tool"}
        vocab = {item["name"] for item in schemes._instruction_vocabulary() if item["name"] in tool_names}
        assert listed == vocab
        assert {"GetPulse", "ExportPaperBibtex", "GetTelepusStatus"} <= listed
        assert all(default.slots(name) == custom.slots(name) and default.slots(name) for name in listed)

        par = object.__new__(PARPermissions)
        monkeypatch.setattr(portal_access_control, "is_active_user_or_resident", lambda actor: actor == "alice")
        seen = []

        def check(declaration, arguments, context, *, log):
            seen.append(declaration)
            assert arguments == [{"user_id": "alice"}, {"user_id": "bob"}]
            assert context.caller == "alice" and not log
            return [None, PermissionError()]

        monkeypatch.setattr(par, "_check", check)
        assert par.readable_ids("GetPulse", "user_id", ["alice", "bob"], actor="alice") == {"alice"}
        assert seen == [contracts.permission_declaration("GetPulse")]
    finally:
        portal_features.contributions.cache_clear()
        catalog.instruction_catalog.cache_clear()
        catalog._catalog.cache_clear()


def test_feature_handlers_match_installed_declarations():
    from management_portal.features import registry as portal_features
    installed = dict(portal_features.contributions("tools.handlers"))
    modules = dict(portal_features.contributions("tools.declarations"))
    assert installed.keys() == modules.keys()
    assert {"paper", "pulse", "telepus"} <= installed.keys()
    for module, handlers in installed.items():
        assert handlers.HANDLERS.keys() == {item.name for item in modules[module].DECLARATIONS
                                            if item.owner == handlers.OWNER}


@pytest.mark.parametrize("missing_hook", ["tools.handlers", "tools.declarations", "both"])
def test_missing_feature_contributions(monkeypatch, registered_portal_tools, missing_hook):
    from management_portal.features import registry as portal_features
    from management_portal.hatg import catalog
    from management_portal.permission_system.scheme import repository

    hooks = ("tools.handlers", "tools.declarations") if missing_hook == "both" else (missing_hook,)
    features = tuple(replace(f, contributions={**f.contributions, **dict.fromkeys(hooks,
        "management_portal.feature_not_installed")}) if f.key == "pulse" else f
        for f in portal_features.FEATURES)
    monkeypatch.setattr(portal_features, "FEATURES", features)
    def clear():
        portal_features.contributions.cache_clear()
        catalog.instruction_catalog.cache_clear()
        catalog._catalog.cache_clear()

    clear()
    try:
        if missing_hook != "both":
            surviving = "tools.handlers" if missing_hook == "tools.declarations" else "tools.declarations"
            with pytest.raises(RuntimeError, match="pulse"):
                portal_features.contributions(surviving)
        else:
            assert "pulse" not in dict(portal_features.contributions("tools.handlers"))
            assert "GetPulse" not in tools.tool_declarations()
            assert all(row["name"] != "pulse" for row in tools.list_tools("alice")["tools"])
            with pytest.raises(InstructionError):
                declaration("GetPulse", scope="script")
            # Installation publishes the declarations of the selected package.
            # A process restart alone keeps using its previous publication.
            from scripts.portal_content_install import install_owner
            install_owner("permission")
            owner = repository.Schemes(store=None)
            assert "GetPulse" not in owner.declarations()
            assert "GetPulse" not in owner.get("default")["rules"]["instructions"]
            assert not owner.compiled("default").slots("GetPulse")
            assert owner.compiled("default").slots("GetTelepusStatus")
            outcome = tools.execute({"tool": "builtin:pulse", "operation": "GetPulse", "arguments": {}}, WEB)
            assert outcome["error"]["code"] == "instruction.unknown"
    finally:
        clear()


@pytest.mark.parametrize("supported", [True, False])
def test_registered_builtin_mount_uses_declared_name_and_authenticated_operation(alias, supported, monkeypatch):
    capabilities = frozenset({"portal_tools"} if supported else ())
    before = invocation(selections=[{"ref": alias["resource_id"], "capabilities": [OP]}],
                        harness_capabilities=capabilities)
    context = Context()
    remote = Mock(return_value={"status": "committed"})
    monkeypatch.setattr(resident_tools, "rpc", remote)
    mounted = assembly.prepare(before, context).harness_tools
    assert context.plans[0]["tool_definitions"] == {alias["resource_id"]: assembly.digest(
        {key: alias[key] for key in ("resource_id", "name", "title", "description", "usage")})}
    if supported:
        tool, = mounted
        assert (tool.capability_ref, tool.name) == (alias["resource_id"], "contacts__" + OP)
        tool.handler({"arguments": ARGS})
        assert remote.call_args.kwargs == {"caller": before.request.metadata["resident_id"]}
    else:
        assert not mounted and not remote.called
        assert context.plans[0]["observations"][0]["reason"] == "provider_tools_unsupported"


def test_mount_record_dispatches_through_existing_business_authorization(alias, operation, monkeypatch):
    before = invocation()
    def remote(method, params, *, caller):
        return tools.execute(params["call"], InstructionContext(caller, "harness"))
    monkeypatch.setattr(resident_tools, "rpc", remote)
    tool, = mount_record(alias, [OP], invocation=before, context=Context()).tools
    assert json.loads(tool.handler({"arguments": ARGS}))["status"] == "committed"
    assert operation.checks == [(OP, before.request.metadata["resident_id"])]
    assert tools.execute(CALL | {"tool": alias["resource_id"]}, InstructionContext("denied", "harness"))["error"]["code"] == "instruction.forbidden"
    assert len(operation.writes) == 1


@pytest.mark.parametrize("supported,reason", [(False, "provider_mcp_unsupported"), (True, "mcp_server")])
def test_mount_record_retains_mcp_usage_without_discovery(supported, reason):
    record = {"resource_id": "tool_0123456789ab", "name": "lookup", "title": "Lookup", "description": "Look up",
              "usage": "Pass a name", "mount": {"type": "mcp", "connection": {
                  "transport": {"type": "stdio", "command": "/missing/test-server"}}}}
    before = invocation(harness_capabilities=frozenset({"native_mcp"} if supported else ()))
    mounted = mount_record(record, [], invocation=before, context=Context())
    assert mounted.tools == []
    assert mounted.observations == [{"ref": record["resource_id"], "observation": "found" if supported else "unknown", "reason": reason}]
    assert mounted.definitions == [{k: record[k] for k in ("resource_id", "name", "title", "description", "usage")}]
