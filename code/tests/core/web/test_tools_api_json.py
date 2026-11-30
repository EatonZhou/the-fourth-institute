"""HTTP JSON decoding at the tool boundary.

:module: execution.harness
:importance: P2
"""
import pytest
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.routing import Route
from starlette.testclient import TestClient

from management_portal.resources import tool_gateway as tools; from management_portal.web import asgi


PATH = "/api/tools/execute"


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setattr(asgi, "_instruction_principal", lambda _: ("alice", "web"))
    monkeypatch.setattr(asgi, "_same_origin", lambda _: True)
    calls = []

    def execute(payload, context):
        calls.append((payload, context))
        return {"status": "committed", "result": {"value": "hello"}}

    monkeypatch.setattr(tools, "execute", execute)
    with TestClient(Starlette(routes=[Route(PATH, asgi.tools_api, methods=["POST"])])) as client:
        yield client, calls


@pytest.mark.parametrize("body", [b'{"tool":', b'{"tool":"\xff"}'], ids=["syntax", "encoding"])
def test_bad_json_returns_invalid_arguments_without_dispatch(endpoint, body):
    client, calls = endpoint
    response = client.post(PATH, content=body, headers={"Content-Type": "application/json"})
    assert calls == []
    assert response.status_code == 400
    payload = response.json()
    assert "schema" not in payload
    assert payload["status"] == "failed"
    assert payload["call_id"] and payload["replayed"] is False
    assert payload["error"]["code"] == "instruction.invalid_arguments"
    assert payload["error"]["commit_state"] == "not_committed"


@pytest.mark.parametrize("error_type", [ClientDisconnect, OSError, RuntimeError])
def test_unexpected_body_read_failure_propagates(endpoint, monkeypatch, error_type):
    client, calls = endpoint
    failure = error_type("body read failed")

    async def broken_json(self):
        raise failure

    monkeypatch.setattr(Request, "json", broken_json)
    with pytest.raises(error_type) as raised:
        client.post(PATH, json={})
    assert raised.value is failure
    assert calls == []


def test_valid_json_preserves_authenticated_call(endpoint):
    client, calls = endpoint
    payload = {"tool": "builtin:example", "operation": "Example", "arguments": {"value": 1}}
    response = client.post(PATH, json=payload, headers={"X-Portal-Resource-Lifecycle": "lifecycle-test"})
    assert response.status_code == 200
    assert response.json() == {"status": "committed", "result": {"value": "hello"}}
    [(forwarded, context)] = calls
    assert forwarded == payload
    assert context.caller == "alice" and context.entry == "web"
    assert context.resource_lifecycle_id == "lifecycle-test"


def test_script_token_routes_capability_with_its_issuer_identity(monkeypatch, tmp_path):
    from management_portal.identity import agent_token_auth as auth; from management_portal.features.paper import translation_binding as paper_translation_binding
    from management_portal.web import web_accounts

    lease = tmp_path / "script-lease"
    lease.touch()
    token = auth.generate_token()
    identity = {"enabled": True, "managed_by": "portal_script_run",
                "caller_id": "alice", "required_scope": "instructions", "lease_path": str(lease),
                "token_lookup": auth.token_lookup(token), "token_hash": auth.hash_token(token)}
    monkeypatch.setattr(auth.get_agent_token_store(), "candidates", lambda _: [(("script_run_one" if identity.get("managed_by") else "alice"), identity)])
    monkeypatch.setattr(web_accounts, "_portal_user_allowed", lambda user: user == "alice")
    actors = []
    monkeypatch.setattr(paper_translation_binding, "inspect_binding",
                        lambda actor: actors.append(actor) or {"workbench_id": "", "lineage_id": "", "resident_id": ""})
    path = "/api/instructions/execute"
    with TestClient(Starlette(routes=[Route(path, asgi.instruction_execute, methods=["POST"])])) as client:
        call = {"instruction": "GetPaperTranslationBinding", "arguments": {}}
        headers = {"Authorization": "Bearer " + token}
        result = client.post(path, json=call, headers=headers)
        assert result.json()["status"] == "committed", result.text
        assert actors == ["alice"]
        identity.pop("managed_by")
        result = client.post(path, json=call, headers={**headers, "X-Portal-Instruction-Scope": "script"})
        assert result.json()["error"]["code"] == "instruction.unknown"
        assert "paper" in result.json()["error"]["message"]
        assert actors == ["alice"]


def test_module_key_and_registered_id_share_mutation_receipt(registered_portal_tools, monkeypatch):
    from management_portal.features.pulse import tools as pulse_tools
    from management_portal.hatg.contracts import InstructionContext

    publications = []

    def publish(actor, payload):
        publications.append((actor, payload))
        return {"publication": {"id": "one"}}

    monkeypatch.setattr(pulse_tools._pulse(), "update_publication", publish)
    context = InstructionContext("sample_admin", "web")
    ref = registered_portal_tools["builtin:pulse"]["resource_id"]
    directory = {row["resource_id"]: row for row in tools.list_tools(context.caller)["tools"]}
    assert directory[ref]["tool_key"] == "builtin:pulse"
    schemas = {cap["name"]: cap["input_schema"] for cap in directory[ref]["capabilities"]}
    assert set(schemas) == {"GetPulse", "PublishPulseItem", "UnpublishPulseItem"}
    arguments = {"source_period": "weekly", "source_key": "w1", "item_id": "one"}
    assert set(schemas["PublishPulseItem"]["required"]) == set(arguments)
    payload = {"operation": "PublishPulseItem", "arguments": arguments, "idempotency_key": "one-publication"}
    first = tools.execute({**payload, "tool": "builtin:pulse"}, context)
    replay = tools.execute({**payload, "tool": ref}, context)
    assert first["status"] == replay["status"] == "committed", (first, replay)
    assert not first["replayed"] and replay["replayed"]
    assert replay["call_id"] == first["call_id"]
    assert replay["result"] == first["result"]
    assert publications == [("sample_admin", {"action": "publish", **arguments})]
