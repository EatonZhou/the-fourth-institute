"""Application tools use business permissions without entering the ISA.

:module: execution.harness
:importance: P1
"""
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
import json
import uuid

import pytest

from management_portal import application_tool_contracts as contracts
from management_portal import application_tools as apps
from management_portal.execution import resident_application_tools as transport
from management_portal.execution import resident_capability_assembly as assembly
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.hatg.declarations import FIXED, R
from management_portal.hatg.kernel import InstructionKernel, OwnerBinding


REF = "application:test.write"
TOOL_REF = "tool_0123456789ab"
DECL = apps.ApplicationToolDeclaration(REF, "ApplicationWrite", "Write a test object",
    parameters=(R("object_id"),), decides=FIXED, target="object_id", mutates=True)
CALL = {"schema": "tfi.application-tool-call.v1", "tool": REF,
        "arguments": {"object_id": "test_one"}}
CONTEXT = InstructionContext("alice", "web")


@pytest.fixture
def operation(monkeypatch):
    from management_common.portal_database import portal_database
    from management_portal.hatg.store import ExecutionStore
    writes, authorizations = [], []
    def handler(inv):
        writes.append(inv.caller)
        return {"object_id": inv.argument("object_id")}
    def authorize(declaration, arguments, context):
        authorizations.append(context.caller)
        if context.caller == "denied":
            raise PermissionError("business permission denied")
    kernel = InstructionKernel(OwnerBinding("web", handlers={DECL.name: handler},
        version_of=lambda inv, obj: 7), catalog={DECL.name: DECL}, authorize=authorize,
        store=ExecutionStore(portal_database(schema="app_test_" + uuid.uuid4().hex[:8])),
        maintenance_lookup=lambda name: DECL)
    monkeypatch.setattr(apps, "tool_declarations", lambda: {REF: DECL})
    monkeypatch.setattr(apps, "kernel", lambda: kernel)
    return kernel, writes, authorizations


def test_independent_kernel_reuses_authorization_idempotency_and_cas(operation):
    kernel, writes, authorized = operation
    payload = {k: v for k, v in CALL.items() if k != "schema"}
    payload.update(idempotency_key="once", expected_version=7)
    first = apps.execute(payload, CONTEXT)
    replay = apps.execute(payload | {"schema": "custom-label"}, CONTEXT)
    assert first.get("error") is None
    assert first["status"] == replay["status"] == "committed", (first, replay)
    assert replay["replayed"] and replay["call_id"] == first["call_id"]
    assert writes == ["alice"] and authorized == ["alice", "alice"]
    conflict = apps.execute(CALL | {"expected_version": 8}, CONTEXT)
    assert conflict["error"]["code"] == "instruction.version_conflict"
    denied = apps.execute(payload, InstructionContext("denied", "web"))
    assert denied["error"]["code"] == "instruction.forbidden"
    assert len(writes) == 1
    assert kernel.maintain()["pruned"] == 0


def test_web_api_accepts_descriptive_schema_and_validates_shape(monkeypatch, operation):
    from starlette.testclient import TestClient
    from starlette.applications import Starlette
    from starlette.routing import Route
    from management_portal import asgi
    client = TestClient(Starlette(routes=[
        Route("/api/application-tools", asgi.application_tools_api, methods=["GET"]),
        Route("/api/application-tools/execute", asgi.application_tools_api, methods=["POST"])]))
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("alice", "web"))
    monkeypatch.setattr(asgi, "_same_origin", lambda request: True)
    for label in ({}, {"schema": "custom-label"}):
        response = client.post("/api/application-tools/execute", json={
            "tool": REF, "arguments": CALL["arguments"], **label})
        assert response.status_code == 200
    for body in ([], {"tool": []}, {"schema": "custom-label"}, CALL | {"caller": "bob"}):
        invalid = client.post("/api/application-tools/execute", json=body)
        assert invalid.status_code == 400
        assert invalid.json()["error"]["code"] == "instruction.invalid_arguments"
    assert operation[1] == ["alice", "alice"]
    assert invalid.json()["schema"] == "tfi.application-tool-result.v1"


def test_arguments_and_caller_cannot_be_injected(operation):
    assert apps.execute(CALL | {"caller": "alice"}, CONTEXT)["status"] == "failed"
    assert apps.execute(CALL | {"arguments": {"caller": "alice"}}, CONTEXT)["status"] == "failed"
    assert operation[1] == []


def test_application_call_uses_business_permission_without_selection_read(operation, monkeypatch):
    from management_portal.hatg import routing
    monkeypatch.setattr(routing, "execute", lambda *_: pytest.fail("selection is not authorization"))
    context = InstructionContext("resident_123456789abc", "harness")
    assert apps.execute(CALL, context)["status"] == "committed"
    assert apps.execute(CALL, InstructionContext("denied", "harness"))["error"]["code"] == "instruction.forbidden"
    assert operation[1] == [context.caller]
    assert operation[2] == [context.caller, "denied"]


def test_actual_catalog_and_permission_union():
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.permission_system.scheme.compiler import declared_decisions

    # Already loaded permission consumers still import the old entry during a rolling restart.
    assert apps.permission_catalog is contracts.permission_catalog
    declarations = apps.registry()[0]
    assert set(declarations) == set(contracts.tool_declarations())
    assert sum(d.ref.startswith("application:paper.") for d in declarations.values()) == 2
    assert {d.name for d in declarations.values() if d.ref.startswith("application:pulse.")} >= {"GetPulse", "PublishPulseItem"}
    assert sum(d.ref.startswith("application:telepus.") for d in declarations.values()) == 10
    isa = instruction_catalog()
    for declaration in declarations.values():
        assert declaration.name not in isa
        assert declared_decisions()[declaration.name] == declaration.decides
        assert apps.permission_declaration(declaration.name).elements == declaration.elements


@dataclass(frozen=True)
class Request:
    operation: str = "turn"
    provider: str = "codex"
    execution_id: str = "execution_test"
    metadata: dict = field(default_factory=lambda: {"resident_id": "resident_123456789abc"})
    runtime_options: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Invocation:
    request: Request = field(default_factory=Request)
    harness_tools: tuple = ()
    recovery_checkpoint: dict = field(default_factory=dict)
    available_harness_tool_names: frozenset = frozenset()
    session: object = field(default_factory=lambda: SimpleNamespace(backend_session_id="", backend_route_id=""))
    harness_capabilities: frozenset = frozenset({"portal_tools"})


class Context:
    def __init__(self):
        self.snapshots, self.events = [], []
    def is_cancelled(self):
        return False
    def record_capability_assembly(self, snapshot):
        self.snapshots.append(snapshot)
    def emit(self, name, payload):
        self.events.append((name, payload))


def invocation(required=False, **changes):
    options = {"runtime_settings": {"capability_config": {
        "tools": [{"ref": TOOL_REF, "enabled": True, "required": required}]}}}
    return Invocation(request=Request(runtime_options=options), **changes)


@pytest.fixture
def rpc(monkeypatch):
    calls = []
    from management_portal.execution import resident_tool_mounts
    from management_portal import tool_mounts
    monkeypatch.setattr(tool_mounts, "portal_function_names", lambda: {DECL.name})
    monkeypatch.setattr(resident_tool_mounts, "read_tool", lambda ref, caller: {
        "resource_id": ref, "title": "Test", "description": "Description", "usage": "Usage",
        "mount": {"type": "portal", "name": DECL.name}})
    def remote(method, params, *, caller):
        calls.append((method, params, caller))
        if method == "application.tools.list":
            return {"tools": [DECL.schema()]}
        return {"status": "committed", "result": {}}
    monkeypatch.setattr(transport, "rpc", remote)
    return calls


def test_default_does_not_discover_apps_and_legacy_builtin_keeps_default(monkeypatch):
    monkeypatch.setattr(transport, "rpc", lambda *a, **k: pytest.fail("unexpected discovery"))
    assert assembly.prepare(Invocation(), Context()).harness_tools == ()
    assert not hasattr(assembly, "current_selection")
    assert not hasattr(apps, "require_selected")


def test_materialization_selection_change_does_not_revoke_business_permission(rpc, operation, monkeypatch):
    from management_portal.hatg import routing
    selected = [{'ref': REF}]
    checks = []
    def settings(call, context):
        checks.append(context.caller)
        return SimpleNamespace(raise_for_error=lambda: {'settings': {'capability_config': {'tools': selected}}})
    monkeypatch.setattr(routing, 'execute', settings)
    remote = transport.rpc
    def execute(method, params, *, caller):
        if method == 'application.tools.execute':
            rpc.append((method, params, caller))
            return apps.execute(params['call'], InstructionContext(caller, 'harness'))
        return remote(method, params, caller=caller)
    monkeypatch.setattr(transport, 'rpc', execute)
    context = Context()
    result = assembly.prepare(invocation(), context)
    tool = result.harness_tools[0]
    assert (tool.name, tool.capability_ref) == (DECL.name, TOOL_REF)
    assert json.loads(tool.handler({"arguments": {"object_id": "one"}}))["status"] == "committed"
    assert rpc[-1][2] == "resident_123456789abc"
    selected.clear()
    repeated = json.loads(tool.handler({'arguments': {'object_id': 'one'}}))
    assert repeated['status'] == 'committed'
    assert checks == []
    assert len(operation[1]) == 2
    assert context.snapshots[0]["application_dependencies"][TOOL_REF]["name"] == DECL.name


def test_recovery_freezes_application_declarations(rpc, monkeypatch):
    context = Context()
    before = invocation()
    assembly.prepare(before, context)
    monkeypatch.setattr(transport, "rpc", lambda *a, **k: {"tools": [DECL.schema() | {"description": "changed"}]})
    recovered = Context()
    result = assembly.prepare(replace(before, recovery_checkpoint={"capability_assembly": context.snapshots[0]}), recovered)
    assert result.harness_tools == ()
    assert any(o["reason"] == "recovery_tool_changed" for o in recovered.snapshots[0]["observations"])


def test_required_unsupported_or_missing_records_reason(rpc, monkeypatch):
    context = Context()
    assert assembly.prepare(invocation(True, harness_capabilities=frozenset()), context).harness_tools == ()
    assert context.snapshots[0]["observations"][0]["reason"] == "provider_tools_unsupported"
    monkeypatch.setattr(transport, "rpc", lambda *a, **k: {"tools": []})
    context = Context()
    assert assembly.prepare(invocation(True), context).harness_tools == ()
    assert context.snapshots[0]["observations"] == [
        {"ref": TOOL_REF, "observation": "missing", "reason": "tool_missing"}]


def test_fixed_session_records_pending_required_mount(rpc):
    old = SimpleNamespace(backend_session_id="existing", backend_route_id="same")
    result = assembly.prepare(invocation(True, session=old), Context())
    assert result.session is old
    assert result.request.runtime_options["resident_assembly"]["tools"][0]["application"] == "pending_session"


def test_web_api_authentication_origin_and_schema(monkeypatch):
    from starlette.testclient import TestClient
    from starlette.applications import Starlette
    from starlette.routing import Route
    from management_portal import asgi
    client = TestClient(Starlette(routes=[
        Route("/api/application-tools", asgi.application_tools_api, methods=["GET"]),
        Route("/api/application-tools/execute", asgi.application_tools_api, methods=["POST"])]))
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("", ""))
    assert client.get("/api/application-tools").status_code == 401
    monkeypatch.setattr(asgi, "_instruction_principal", lambda request: ("alice", "web"))
    monkeypatch.setattr(asgi, "_same_origin", lambda request: False)
    assert client.post("/api/application-tools/execute", json=CALL).status_code == 403
    monkeypatch.setattr(asgi, "_same_origin", lambda request: True)
    assert {t["ref"] for t in client.get("/api/application-tools").json()["tools"]} == set(contracts.tool_declarations())
    result = client.post("/api/application-tools/execute", json={"schema": "bad"})
    assert result.status_code == 400
    assert result.json()["schema"] == "tfi.application-tool-result.v1"


def test_signed_rpc_uses_authenticated_actor_and_rejects_tampering(monkeypatch):
    import io
    from pathlib import Path
    from management_common.rpc_auth import RpcAuthenticator, sign_rpc_auth
    from management_portal.web_instruction_server import _Handler
    key = b"test-signing-key-32-bytes-long!!!!"
    authenticator = RpcAuthenticator(Path("unused"), key=key)
    seen = []
    monkeypatch.setattr(apps, "execute", lambda call, context: seen.append(context.caller) or {"status": "committed"})
    def request(params, signed_params=None):
        method = "application.tools.execute"
        auth = sign_rpc_auth(key, method, signed_params or params, actor="resident_123456789abc")
        handler = object.__new__(_Handler)
        handler.server = SimpleNamespace(rpc_auth=authenticator)
        handler.rfile = io.BytesIO(json.dumps({"id": "request1", "method": method,
            "params": params, "auth": auth}).encode() + b"\n")
        handler.wfile = io.BytesIO()
        handler.handle()
        return json.loads(handler.wfile.getvalue())
    params = {"call": CALL, "caller": "alice"}
    assert request(params)["ok"]
    assert seen == ["resident_123456789abc"]
    assert not request(params | {"execution_id": "tampered"}, signed_params=params)["ok"]
    assert seen == ["resident_123456789abc"]


@pytest.mark.parametrize("required", [False, True])
def test_catalog_failure_is_observed(rpc, monkeypatch, required):
    def unavailable(*args, **kwargs):
        raise ConnectionError("unavailable")
    monkeypatch.setattr(transport, "rpc", unavailable)
    context = Context()
    assert assembly.prepare(invocation(required), context).harness_tools == ()
    assert context.snapshots[0]["observations"][0]["reason"] == "application_catalog_unavailable"


def test_independent_catalog_does_not_open_isa(operation):
    kernel = operation[0]
    result = kernel.execute(InstructionCall("ListInstructions"), CONTEXT)
    assert result.error["code"] == "instruction.unknown"


def test_fingerprint_uses_injected_parameter_contract():
    from management_portal.hatg.store import fingerprint
    from management_portal.hatg.declarations import P
    declaration = replace(DECL, parameters=(R("object_id"), P("optional"), P("value", "any")))
    plain = InstructionCall(DECL.name, {"object_id": "test"})
    omitted = InstructionCall(DECL.name, {"object_id": "test", "optional": None})
    null_value = InstructionCall(DECL.name, {"object_id": "test", "value": None})
    assert fingerprint(plain, declaration) == fingerprint(omitted, declaration)
    assert fingerprint(plain, declaration) != fingerprint(null_value, declaration)


def test_model_tool_exposes_call_controls_without_mixing_business_arguments(rpc, monkeypatch):
    monkeypatch.setattr(transport, 'current_tool_call_id', lambda: 'same-model-call')
    tools, _, _ = transport.materialize([{'ref': TOOL_REF, 'portal_name': DECL.name}], caller=CONTEXT.caller, execution_id='exec_test')
    tool = tools[0]
    assert tool.input_schema['properties']['arguments'] == DECL.schema()['input_schema']
    tool.handler({'arguments': {'object_id': 'one'}, 'expected_version': 7})
    call = rpc[-1][1]['call']
    assert call == {'schema': 'tfi.application-tool-call.v1', 'tool': REF,
        'arguments': {'object_id': 'one'}, 'expected_version': 7,
        'idempotency_key': 'tool:same-model-call'}
    tool.handler({'arguments': {'object_id': 'one'}, 'idempotency_key': 'business-key'})
    assert rpc[-1][1]['call']['idempotency_key'] == 'business-key'
    with pytest.raises(ValueError):
        tool.handler({'arguments': {}, 'caller': 'someone_else'})


def test_web_maintenance_recovers_application_receipt_without_isa_registration(operation, monkeypatch):
    from management_portal import web_isa
    from management_portal.hatg.kernel import now_iso
    from management_portal.hatg import store
    original, writes, _ = operation
    receipt = apps.execute(CALL, CONTEXT)
    assert receipt['status'] == 'committed'
    original.store.finish(receipt['call_id'], status='failed', now=now_iso(),
        result={'object_id': 'test_one'}, error={'code': 'instruction.projection_pending',
        'message': 'retry projection', 'commit_state': 'committed',
        'details': {'projection_failures': [{'kind': 'test_projection'}]}})
    recovered = []
    recover = OwnerBinding("web", handlers={}, recover_projections=lambda failures, inv:
                           recovered.append((inv.name, failures)))
    default = InstructionKernel(recover, store=original.store, catalog={})
    assert default.maintain()["projections"] == 1
    assert not recovered
    assert original.store.get(receipt['call_id'])['error']['details']['reason'] == 'instruction_retired'
    # The ISA-only kernel retires unknown operations. Recreate the pending
    # projection fixture before exercising the Web application's own lookup.
    original.store.finish(receipt['call_id'], status='failed', now=now_iso(),
        result={'object_id': 'test_one'}, error={'code': 'instruction.projection_pending',
        'message': 'retry projection', 'commit_state': 'committed',
        'details': {'projection_failures': [{'kind': 'test_projection'}]}})

    monkeypatch.setattr(contracts, "tool_declarations", lambda: {REF: DECL})
    monkeypatch.setattr(web_isa, "binding", lambda: recover)
    monkeypatch.setattr(web_isa, "InstructionKernel", lambda binding, **kwargs:
                        InstructionKernel(binding, catalog={}, **kwargs))
    monkeypatch.setattr(store, "ExecutionStore", lambda _database: original.store)
    maintenance = web_isa.build_kernel()
    assert maintenance.maintain()['projections'] == 1
    assert recovered[0][0] == DECL.name
    assert original.store.get(receipt['call_id'])['status'] == 'committed'
    assert writes == ['alice']


def test_permission_queries_and_discovery_only_load_tool_declarations(monkeypatch):
    from management_portal import portal_features, permission_system, portal_access_control
    from management_portal.permission_system import schemes
    from management_portal.permission_system.par import PARPermissions
    from management_portal.permission_system.scheme import repository

    original_load = portal_features._load
    forbidden = {feature.contributions["resident.tools"] for feature in portal_features.FEATURES
                 if "resident.tools" in feature.contributions}

    def declarations_only(reference):
        assert reference not in forbidden, reference
        return original_load(reference)

    monkeypatch.setattr(portal_features, "_load", declarations_only)
    portal_features.contributions.cache_clear()
    try:
        owner = repository.Schemes(store=None)
        default = owner.compiled("default")
        custom = owner.compile({**owner.get("default")["rules"], "scheme_id": "local_apps"})
        listed = {tool["name"] for tool in apps.list_tools("alice")["tools"]}
        vocab = {item["name"] for item in schemes._instruction_vocabulary() if item["category"] == "application"}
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


def test_legacy_resident_tools_contribution_keeps_declarations_and_web_bindings(monkeypatch):
    from management_portal import portal_features

    installed = portal_features.contributions("resident.tools")
    pure = dict(portal_features.contributions("resident.tool_declarations"))
    assert set(dict(installed)) == set(pure) == {"paper", "pulse", "telepus"}
    for feature, module in installed:
        assert module.DECLARATIONS is pure[feature].DECLARATIONS
        assert module.HANDLERS.keys() == {declaration.name for declaration in module.DECLARATIONS}

    def legacy_contributions(hook):
        return installed if hook == "resident.tools" else ()

    monkeypatch.setattr(contracts, "contributions", legacy_contributions)
    monkeypatch.setattr(apps, "contributions", legacy_contributions)
    apps.registry.cache_clear()
    try:
        declarations, handlers, versions = apps.registry()
        permissions = contracts.permission_catalog()
        for _feature, module in installed:
            for declaration in module.DECLARATIONS:
                assert declarations[declaration.ref] is permissions[declaration.name] is declaration
                assert handlers[declaration.name] is module.HANDLERS[declaration.name]
        assert versions["GetTelepusWeixinBinding"] is dict(installed)["telepus"].version_of
    finally:
        apps.registry.cache_clear()


@pytest.mark.parametrize("missing_hook", ("resident.tools", "resident.tool_declarations"))
def test_missing_tool_module_is_omitted_from_web_and_permission_schemes(monkeypatch, missing_hook):
    from management_portal import portal_features
    from management_portal.hatg.contracts import InstructionError
    from management_portal.permission_system.scheme.compiler import SchemeError
    from management_portal.permission_system.scheme import repository

    features = tuple(replace(feature, contributions={
        **feature.contributions, missing_hook: "management_portal.feature_not_installed",
    }) if feature.key == "pulse" else feature for feature in portal_features.FEATURES)
    monkeypatch.setattr(portal_features, "FEATURES", features)
    monkeypatch.setattr(apps, "kernel", lambda: pytest.fail("unknown tools cannot initialize the execution kernel"))
    portal_features.contributions.cache_clear()
    try:
        assert "pulse" not in dict(portal_features.contributions("resident.tools"))
        assert "application:pulse.read" not in {tool["ref"] for tool in apps.list_tools("alice")["tools"]}
        with pytest.raises(InstructionError) as raised:
            contracts.permission_declaration("GetPulse")
        assert raised.value.code == "instruction.unknown"
        receipt = apps.execute({"schema": "tfi.application-tool-call.v1", "tool": "application:pulse.read"}, CONTEXT)
        assert receipt["error"]["code"] == "instruction.unknown"

        owner = repository.Schemes(store=None)
        assert not owner.compiled("default").slots("GetPulse")
        assert not owner.compile({**owner.get("default")["rules"], "scheme_id": "local_apps"}).slots("GetPulse")
        with pytest.raises(SchemeError, match="A 元素不存在"):
            owner.compile({**repository.builtin_documents()["default"], "scheme_id": "local_apps"})
    finally:
        portal_features.contributions.cache_clear()


@pytest.mark.parametrize("supported", [True, False])
def test_registered_portal_mount_uses_declared_name_and_authenticated_operation(rpc, monkeypatch, supported):
    from management_portal.execution import resident_tool_mounts
    from management_portal import tool_mounts

    rid = "tool_0123456789ab"
    before = invocation(harness_capabilities=frozenset({"portal_tools"} if supported else ()))
    before.request.runtime_options["runtime_settings"]["capability_config"]["tools"] = [{"ref": rid, "required": True}]
    reads = []
    def read(ref, *, actor):
        reads.append((ref, actor))
        return json.dumps({"resource_type": "tool", "resource_id": rid, "title": "Test",
                           "description": "Description", "usage": "Usage",
                           "mount": {"type": "portal", "name": DECL.name}}).encode(), "application/json", {}
    monkeypatch.undo()
    monkeypatch.setattr(transport, "rpc", lambda method, params, caller: ({"tools": [DECL.schema()]} if method == "application.tools.list" else (rpc.append((method, params, caller)) or {"status": "committed"})))
    monkeypatch.setattr(resident_tool_mounts, "get_resource_service", lambda: SimpleNamespace(read_content=read))
    monkeypatch.setattr(tool_mounts, "portal_function_names", lambda: {DECL.name})
    context = Context()
    result = assembly.prepare(before, context)
    assert reads == [(rid, before.request.metadata["resident_id"])]
    snapshot = context.snapshots[0]
    assert snapshot["tool_definitions"] == [
        {"resource_id": rid, "title": "Test", "description": "Description", "usage": "Usage"}]
    if supported:
        mounted, = result.harness_tools
        assert (mounted.capability_ref, mounted.name) == (rid, DECL.name)
        mounted.handler({"arguments": {"object_id": "one"}})
        method, params, caller = rpc[-1]
        assert (method, params["call"]["tool"], caller) == ("application.tools.execute", REF, reads[0][1])
    else:
        assert not result.harness_tools and not rpc
        assert snapshot["observations"] == [
            {"ref": rid, "observation": "found", "reason": "provider_tools_unsupported"}]


def test_mount_record_dispatches_through_existing_business_authorization(operation, monkeypatch):
    from management_portal.execution.resident_tool_mounts import mount_record
    from management_portal import tool_mounts
    from management_portal.hatg import routing

    before = invocation()
    current = before.request.metadata["resident_id"]
    checks = []
    monkeypatch.setattr(tool_mounts, "portal_function_names", lambda: {DECL.name})
    monkeypatch.setattr(routing, "execute", lambda *args: SimpleNamespace(
        raise_for_error=lambda: {"settings": {"capability_config": {"tools": [{"ref": REF}]}}}))
    def remote(method, params, *, caller):
        if method == "application.tools.list":
            return {"tools": [DECL.schema()]}
        checks.append((caller, params["execution_id"]))
        return apps.execute(params["call"], InstructionContext(caller, "harness"))
    monkeypatch.setattr(transport, "rpc", remote)
    record = {"resource_id": "tool_0123456789ab", "title": "Write", "description": "Write object",
              "usage": "Pass object_id", "mount": {"type": "portal", "name": DECL.name}}
    mounted = mount_record(record, [], invocation=before, context=Context())
    tool, = mounted.tools
    assert json.loads(tool.handler({"arguments": {"object_id": "one"}}))["status"] == "committed"
    assert operation[1:] == ([current], [current])
    assert checks == [(current, before.request.execution_id)]
    assert mounted.observations == [{"ref": record["resource_id"], "observation": "found", "reason": "assembled"}]


@pytest.mark.parametrize("supported,selected,reason", [
    (False, ["echo"], "provider_tools_unsupported"), (True, [], "unselected")])
def test_mount_record_retains_mcp_usage_without_discovery(supported, selected, reason):
    from management_portal.execution.resident_tool_mounts import mount_record

    record = {"resource_id": "tool_0123456789ab", "title": "Lookup", "description": "Look up",
              "usage": "Pass a name", "mount": {"type": "mcp", "connection": {
                  "schema": "tfi.mcp-connection.v1", "protocol_version": "2025-06-18",
                  "transport": {"type": "stdio", "command": "/missing/test-server"}}}}
    before = invocation(required=True, harness_capabilities=frozenset({"portal_tools"} if supported else ()))
    mounted = mount_record(record, selected, invocation=before, context=Context())
    assert mounted.tools == []
    assert mounted.observations == [{"ref": record["resource_id"], "observation": "found", "reason": reason}]
    assert mounted.definitions == [{k: record[k] for k in ("resource_id", "title", "description", "usage")}]
