"""Antigravity's ACP boundary, account isolation and official runtime installation.

:module: spec.design-governance
:design: decision_44f8f67d7390
:importance: P2
"""
from tests.support.antigravity_test_support import FAKE, agent, context, invocation, requests
import hashlib
import io
import json
import os
import sqlite3
from pathlib import Path
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock
import tarfile

import pytest

from management_portal.execution.providers import antigravity_accounts as accounts, antigravity_runtime as runtime
from management_portal.execution.providers.antigravity_client import AcpClient, AcpError, AuthenticationRequired
from management_portal.execution.providers.antigravity.cli_backend import AntigravityCliBackend as AntigravityBackend
from management_portal.execution.turn_continuation import ProviderTurnEnded
from management_portal.execution.providers.failures import ProviderOutcomeUnknown
from management_portal.execution.harness.core import HarnessTool
from tests.core.execution import capability_contracts











def test_images_reach_acp_on_new_and_resumed_sessions(agent):
    from PIL import Image
    import base64
    from management_portal.execution.contracts import InputMedia
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    from management_portal.society_service.resident import media_domain as media_domain, execution_provider as resident_execution_provider
    from management_portal.web.views import resident_chat_projection

    source = agent / "diagram.png"
    Image.new("RGB", (7, 5), "blue").save(source)
    original = source.read_bytes()
    media = media_domain.resident_input_media(
        [{"media_type": "image", "source": str(source)}], actor="test",
        resident_id="resident_111111111111", content="", workspace_roots=(agent,))
    staged = media_domain.stage_resident_input_images(media, agent / "staged", "msg-image")
    source.unlink()  # accepted media must survive deletion of the composer copy
    image = InputMedia.from_payload(staged[0])
    record = {"backend": "antigravity", "provider_profile": "one"}
    text = media_domain.provider_message_with_native_media(record, f"Read [image: {source}]", staged)
    assert str(source) not in text
    backend = AntigravityBackend()
    first = backend.execute(invocation(agent, text, media=[image], owner=False), context()[0])
    second = backend.execute(invocation(agent, "next", sid=first.backend_session_id, media=[image],
                                        owner=False, execution="execution-next"), context()[0])
    digest = hashlib.sha256(original).hexdigest()
    assert first.output["message"] == text + ":image:image/png:" + digest
    assert second.output["message"] == "next:image:image/png:" + digest
    prompts = [r["params"]["prompt"] for r in requests(agent) if r["method"] == "session/prompt"]
    assert len(prompts) == 2
    for prompt in prompts:
        assert len(prompt) == 2
        assert prompt[1]["mimeType"] == "image/png"
        assert base64.b64decode(prompt[1]["data"]) == original
    assert AGENT_PROVIDERS["antigravity"].media
    capabilities = resident_execution_provider.capability_projection(record)
    assert capabilities["image_input"] is True
    projected = resident_chat_projection.project_session({"resident_id": "resident_111111111111",
        "resident": record, "backend_capabilities": capabilities, "allows": {"DeliverMessage": True}}, "test")
    assert projected["chat_workspace"]["composer"]["can_attach"] is True


@pytest.mark.parametrize("suffix,body", [(".txt", b"attachment verification: 7149"),
                                          (".csv", b"name,value\nverification,7149\n")])
def test_file_attachments_reach_acp_and_are_read_through_offered_tools(agent, suffix, body):
    from management_portal.society_service.resident import media_domain as media_domain
    path = agent / ("attachment" + suffix)
    path.write_bytes(body)
    media = media_domain.resident_input_media(
        [{"media_type": "file", "source": str(path)}], actor="test",
        resident_id="resident_111111111111", content="Read this file", workspace_roots=(agent,))
    from management_portal.execution.message_projection import inline_message_text
    text = inline_message_text([
        {"type": "text", "text": "Read this file "}, {"type": "file", "source": str(path)},
    ], {item["reference_source"]: item["source"] for item in media})
    seen = []
    def read_file(args):
        assert Path(args["path"]) == path
        seen.append(args["path"])
        return path.read_bytes().decode("utf-8")
    tool = HarnessTool("read_file", "Read the authorized attachment", {"type": "object"}, read_file)
    result = AntigravityBackend().execute(invocation(agent, text, tools=[tool], owner=False), context()[0])
    assert seen == [str(path)]
    assert result.output["message"] == text + ":" + body.decode("utf-8")
    prompt = next(r["params"]["prompt"] for r in requests(agent) if r["method"] == "session/prompt")
    assert prompt == [{"type": "text", "text": text}]
    # Plain user text is never reinterpreted as an authorized embedded resource.
    assert all(block["type"] != "resource_link" for block in prompt)


def test_runtime_without_images_rejects_before_authentication_or_prompt(agent, monkeypatch):
    from PIL import Image
    from management_portal.execution.contracts import InputMedia
    path = agent / "input.png"
    Image.new("RGB", (1, 1)).save(path)
    monkeypatch.setattr(accounts, "environment", lambda account: {"GEMINI_HOME": str(agent), "FAKE_NO_IMAGES": "1"})
    with pytest.raises(ValueError, match="does not support image"):
        AntigravityBackend().execute(invocation(agent, media=[InputMedia("image", "local_path", str(path))]), context()[0])
    assert [r["method"] for r in requests(agent)] == ["initialize"]


def test_catalog_reads_snapshots_without_starting_acp(agent, monkeypatch):
    cache = agent / "catalog"
    cache.mkdir()
    monkeypatch.setattr(accounts, "account_runtime", lambda *args: cache)
    (cache / "catalog.json").write_text(json.dumps({"observed_at": time.time(), "capabilities": {"media": False}}))
    (cache / "catalog.json").chmod(0o600)
    assert accounts.catalog("one") == {}
    assert not (agent / "requests.jsonl").exists()
    native = {"models": {"currentModelId": "text", "availableModels": [{"modelId": "text"}]}}
    accounts.save_catalog("antigravity_one", native, {"promptCapabilities": {"image": False}})
    assert accounts.catalog("one")["capabilities"]["media"] is False
    assert not (agent / "requests.jsonl").exists()


def test_session_model_default_and_explicit_recovery(agent, monkeypatch):
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    from management_portal.execution.providers.antigravity.cli_backend import AntigravityModelUnavailable

    definition = AGENT_PROVIDERS["antigravity"]
    adapter = definition.runtime_adapter()
    saved = accounts.save_catalog("antigravity_one", {
        "models": {"currentModelId": "retired", "availableModels": [{"modelId": "retired"}]},
    }, {"promptCapabilities": {"image": True}})
    assert definition.runtime_capabilities()["session_model_default"]
    assert adapter.validate_updates(definition, "one", {}, {"model": ""}) == {"model": ""}
    with pytest.raises(ValueError, match="permission preset"):
        adapter.validate_updates(definition, "one", {}, {"permission_preset": "unknown"})
    with monkeypatch.context() as clock:
        clock.setattr(accounts.time, "time", lambda: saved["observed_at"] + 301)
        expired = accounts.catalog("one")
        assert expired["models"] == ["retired"] and expired["default_model"] == "retired"
        assert expired["expires_at"] < time.time()
        assert expired["capabilities"]["media"] is True
    assert not (agent / "requests.jsonl").exists()
    inv = invocation(agent)
    inv.request.runtime_options["model"] = adapter.reconcile(definition, "one", {})["model"]
    assert inv.request.runtime_options["model"] == ""
    result = AntigravityBackend().execute(inv, context()[0])
    assert result.output["model"] == "gemini-test"

    inv = invocation(agent, sid=result.backend_session_id)
    inv.request.runtime_options["model"] = adapter.reconcile(definition, "one", {"model": "retired"})["model"]
    assert inv.request.runtime_options["model"] == "retired"
    start = len(requests(agent))
    with pytest.raises(AntigravityModelUnavailable, match="retired") as refused:
        AntigravityBackend().execute(inv, context()[0])
    assert refused.value.error_code == "provider_model_unavailable"
    assert [row["method"] for row in requests(agent)[start:]] == ["initialize", "session/load", "session/close"]
    settings = adapter.validate_updates(definition, "one", {"model": "retired"}, {"model": "gemini-test"})
    inv.request.runtime_options.update(settings)
    recovered = AntigravityBackend().execute(inv, context()[0])
    assert (recovered.backend_session_id, recovered.output["model"]) == (result.backend_session_id, "gemini-test")


@pytest.mark.parametrize("legacy", [False, True])
def test_orchestrator_selects_only_account_advertised_variants(agent, monkeypatch, legacy):
    from management_portal.society_service.resident import session_backend_domain as commands

    monkeypatch.setattr(commands.resident_backend, "execution_account",
                        lambda record: {"backend_route_id": record["backend_route_id"]})
    models = [("gemini-hydrogen", "Gemini Hydrogen"), ("native-planner-a", "Orchestrator (Neon)"),
              ("gemini-pro-orchestrator", "Orchestrator (Carbon)")]

    def save(choices):
        if legacy:
            session = {"models": {"currentModelId": choices[0][0],
                                  "availableModels": [{"modelId": key, "name": label} for key, label in choices]}}
        else:
            session = {"configOptions": [{"id": "model", "category": "model", "currentValue": choices[0][0],
                                          "options": [{"value": key, "name": label} for key, label in choices]}]}
        accounts.save_catalog("antigravity_one", session, {})

    def command(content, writable=True):
        return commands.handle_resident_native_command(
            {"backend": "antigravity", "backend_route_id": "one"}, content, {"model": "gemini-hydrogen"},
            session_id="", cwd=str(agent), actor="tester", can_update_runtime=writable,
            can_manage_permissions=False, scope_label="probe", updated_at="2026-11-22T00:00:00Z", token_usage={}, goal={})

    save(models)
    offered = command("/orchestrator")
    assert "/orchestrator native-planner-a" in offered["content"]
    assert "/orchestrator gemini-hydrogen" not in offered["content"]
    assert not offered["updates"]
    assert not command("/orchestrator gemini-hydrogen")["updates"]
    assert not command("/orchestrator native-planner-a", writable=False)["updates"]
    selected = command("/orchestrator native-planner-a")["updates"]
    assert selected["model"] == "native-planner-a"
    assert selected["runtime_settings_authority"] == "portal_manual"
    save([models[0], models[2]])
    assert command("/orchestrator")["updates"]["model"] == "gemini-pro-orchestrator"
    save(models[:1])
    assert "未提供" in command("/orchestrator")["content"]
    swarm = command("/swarm 分工测试")
    assert swarm["handled"] and not swarm["updates"] and not swarm["command_payload"]
    assert "未提供原生 Swarm" in swarm["content"]
    assert not (agent / "requests.jsonl").exists()

    monkeypatch.setattr(accounts, "environment", lambda _: {
        "GEMINI_HOME": str(agent), "FAKE_ORCHESTRATOR_MODEL": selected["model"],
    })
    turn = invocation(agent)
    turn.request.runtime_options["model"] = selected["model"]
    assert AntigravityBackend().execute(turn, context()[0]).output["model"] == "native-planner-a"
    configured = next(call for call in requests(agent) if call["method"] == "session/set_config_option")
    assert configured["params"]["value"] == "native-planner-a"


def test_first_account_check_discovers_and_verifies_the_native_default(agent, monkeypatch):
    from management_portal.execution.accounts import setup as setup
    from management_portal.execution.backend_contracts import BackendInvocation
    from management_portal.execution.native.options import prepare_invocation

    row = {"provider": "antigravity", "kind": "subscription_login", "account_id": "antigravity_one",
           "route_id": "one", "enabled": True, "version": 1}
    submitted = []
    snapshot = {}

    def submit(request):
        submitted.append(request)
        return SimpleNamespace(execution_id=request.execution_id)

    client = SimpleNamespace(submit=submit, status=lambda _, *, actor: snapshot)
    monkeypatch.setattr(setup, "ExecutionClient", lambda: client)
    monkeypatch.setattr(setup, "account", lambda _: row)
    monkeypatch.setattr(setup, "catalog", lambda _: accounts.catalog("one"))
    monkeypatch.setattr(setup.provider_updates, "runtime_available", lambda _: True)
    monkeypatch.setattr(setup.provider_updates, "STATE_ROOT", agent)
    arguments = {"account_id": row["account_id"], "model": ""}
    inv = SimpleNamespace(argument=arguments.get, caller="tester")

    assert accounts.catalog("one") == {}
    receipt = setup.check(inv)
    assert len(submitted) == 1
    assert not (agent / "requests.jsonl").exists()
    request = submitted[0]
    turn = BackendInvocation(request, SimpleNamespace(backend_route_id="one", backend_session_id=""),
                             request.prompt, "", False, True)
    result = AntigravityBackend().execute(prepare_invocation(turn), context()[0])
    calls = requests(agent)
    assert all(call["method"] != "session/set_config_option" for call in calls)  # CLI already selected the default.
    assert sum(call["method"] == "session/prompt" for call in calls) == 1
    native_session = next(call["params"] for call in calls if call["method"] == "session/new")
    assert native_session["cwd"] != request.cwd and native_session["mcpServers"] == []
    assert accounts.catalog("one")["default_model"] == "gemini-test"

    execution_id = receipt["execution_id"]
    snapshot.update(execution_id=execution_id, status="completed", request=request.to_payload(),
                    result={"output": result.output})
    checked = setup._check_result(row["account_id"], execution_id, inv.caller)
    assert checked["passed"] and checked["model"] == "gemini-test"
    snapshot["result"]["output"] = {"message": result.output["message"]}
    assert not setup._check_result(row["account_id"], execution_id, inv.caller)["passed"]


def test_input_media_validation_never_silently_drops_images(agent, monkeypatch):
    from PIL import Image
    from management_portal.execution.providers import antigravity_input_media as media
    from management_portal.execution.contracts import InputMedia
    path = agent / "input.png"
    Image.new("RGB", (1, 1)).save(path)
    local = InputMedia("image", "local_path", str(path), "image/png")
    with pytest.raises(ValueError, match="staged locally"):
        media.prompt_content("", [InputMedia("image", "url", "https://example.com/image.png")])
    with pytest.raises(ValueError, match="at most 20"):
        media.prompt_content("", [local] * 21)
    with pytest.raises(ValueError, match="matching MIME"):
        media.prompt_content("", [InputMedia("image", "local_path", str(path), "image/jpeg")])
    with monkeypatch.context() as m:
        m.setattr(media, "MAX_IMAGE_BYTES", 8)
        with pytest.raises(ValueError, match="20 MiB"):
            media.prompt_content("", [local])
    with monkeypatch.context() as m:
        m.setattr(media, "MAX_TURN_IMAGE_BYTES", path.stat().st_size)
        with pytest.raises(ValueError, match="40 MiB"):
            media.prompt_content("", [local, local])
    path.write_text("not an image")
    with pytest.raises(ValueError, match="valid image"):
        AntigravityBackend().execute(invocation(agent, media=[local]), context()[0])
    assert not (agent / "requests.jsonl").exists()
    path.unlink()
    with pytest.raises(ValueError, match="readable file"):
        media.prompt_content("", [local])


@pytest.mark.parametrize("format,mime", [("PNG", "image/png"), ("JPEG", "image/jpeg"),
                                        ("WEBP", "image/webp")])
def test_supported_image_formats_preserve_bytes(agent, format, mime):
    import base64
    from PIL import Image
    from management_portal.execution.providers.antigravity_input_media import prompt_content
    from management_portal.execution.contracts import InputMedia
    path = agent / "image.bin"
    Image.new("RGB", (2, 3), "green").save(path, format=format)
    block = prompt_content("look", [InputMedia("image", "local_path", str(path), mime)])[1]
    assert block["mimeType"] == mime
    assert base64.b64decode(block["data"]) == path.read_bytes()


def test_static_gif_is_converted_and_animation_is_rejected(agent):
    import base64
    from PIL import Image
    from management_portal.execution.providers.antigravity_input_media import prompt_content
    from management_portal.execution.contracts import InputMedia
    path = agent / "image.gif"
    frame = Image.new("RGB", (2, 3), "green")
    frame.save(path)
    media = InputMedia("image", "local_path", str(path), "image/gif")
    block = prompt_content("look", [media])[1]
    assert block["mimeType"] == "image/png"
    with Image.open(io.BytesIO(base64.b64decode(block["data"]))) as converted:
        assert converted.convert("RGB").tobytes() == frame.tobytes()
    frame.save(path, save_all=True, append_images=[Image.new("RGB", (2, 3), "red")])
    with pytest.raises(ValueError, match="animated GIF"):
        prompt_content("look", [media])


def test_turn_serves_portal_tools_and_reports_native_events_and_usage(agent):
    seen = []
    tool = HarnessTool("read_resource", "Read resource", {"type": "object"}, lambda args: seen.append(args) or "resource text")
    inv = invocation(agent, tools=[tool])
    ctx, events, state = context()
    result = AntigravityBackend().execute(inv, ctx)
    assert result.output["message"] == "hello:resource text"
    assert result.backend_session_id == "google-session-1"
    assert result.usage == {
        "last": {"inputTokens": 80, "outputTokens": 6, "totalTokens": 86},
        "context": {"inputTokens": 80},
        "modelContextWindow": 1000,
    }
    assert seen == [{"id": "resource-one"}]
    capability_contracts.check_tool_events(events)
    observed = [call.args[0] for call in inv.provider_event_processor.process_event.call_args_list]
    capability_contracts.check_tool_events(observed)
    assert any(e["method"] == "thread/tokenUsage/updated" for e in observed)
    assert sum(e["method"] == "thread/tokenUsage/updated" for e in observed) == 1
    assert any(e["method"] == "thread/tokenUsage/updated" for e in events)
    assert sum(kind == "provider_input_bound" for kind, _ in state["execution_events"]) == 1
    assert state["context"] == {"input_tokens": 80} and state["window"] == 1000
    assert state["phase"] == "completed"
    created = next(r["params"] for r in requests(agent) if r["method"] == "session/new")
    assert created["_meta"]["antigravity"]["systemPrompt"] == {"append": "All Portal rules"}
    assert set(created["_meta"]["antigravity"]) == {"systemPrompt"}


def test_resume_uses_native_history_without_replaying_it(agent):
    backend = AntigravityBackend()
    first = backend.execute(invocation(agent), context()[0])
    from management_portal.execution.agent_data.data_store import get_agent_data_store, utc_now

    current = invocation(agent, "next", sid=first.backend_session_id, execution="execution-next")
    current.request.metadata = {"fork_context_input": {"segments": [{"segment_id": "portal-only"}]}}
    rid = current.request.agent_id = "resident_acptest"
    current.session.binding_id = f"resident:{rid}"
    current.session.is_new_backend_session = False
    store = get_agent_data_store()
    session = store.ensure_provider_session(provider="antigravity", backend_route_id="one",
        backend_session_id=first.backend_session_id, agent_id=rid, actor_ref="test")
    ref = current.session.provider_session_ref = session["provider_session_ref"]
    with pytest.raises(KeyError, match="portal-only"):
        backend.prepare_context_seed(current)
    store.begin_execution(execution_id="acp-first", agent_id=rid, actor_ref="test",
                          provider="antigravity", started_at=utc_now())
    store.bind_execution_provider_session("acp-first", provider_session_ref=ref)
    store.record_input_acceptance("acp-first", agent_id=rid, provider_turn_id="first-turn")
    second = backend.execute(backend.prepare_context_seed(current), context()[0])
    assert second.backend_session_id == first.backend_session_id
    assert second.output["message"] == "next"
    rows = requests(agent)
    assert [r["params"]["prompt"][0]["text"] for r in rows if r["method"] == "session/prompt"] == ["hello", "next"]
    assert len([r for r in rows if r["method"] == "session/load"]) == 1


def test_release_keeps_provider_history_but_a_cleared_binding_starts_a_new_session(agent):
    """释放不发远端删除；Portal 清除绑定后下一输入使用 session/new 而非旧会话 load。"""
    backend = AntigravityBackend()
    first = backend.execute(invocation(agent), context()[0])
    before = requests(agent)
    release = invocation(agent, sid=first.backend_session_id, execution='execution-release')
    release.request.operation = 'release'
    backend.execute(release, context()[0])
    assert requests(agent) == before, 'release must not contact Google or delete its stored history'
    backend.execute(invocation(agent, 'new context', sid='', execution='execution-after-clear'), context()[0])
    rows = requests(agent)
    assert len([r for r in rows if r['method'] == 'session/new']) == 2
    assert not [r for r in rows if r['method'] == 'session/load']


@pytest.mark.parametrize("prompt", ["multi-step", "interleaved-answer"])
def test_tool_progress_is_separate_from_final_answer(agent, prompt):
    from management_portal.execution.event_projection import project_events

    ctx, events, _ = context()
    result = AntigravityBackend().execute(invocation(agent, prompt), ctx)
    start = next(i for i, e in enumerate(events) if e["method"] == "item/started"
                 and e["params"]["item"]["id"] == "native-1")
    visible = project_events(events[:start], "execution-test")["outputs"]
    assert [(m["text"], m["phase"]) for m in visible] == [("Checking a file.", "commentary")]
    assert result.output["message"] == "Final answer."
    messages = [e["params"]["item"] for e in events if e["method"] == "item/completed"
                and e["params"]["item"]["type"] == "agentMessage"]
    assert [(m["text"], m["phase"]) for m in messages] == [
        ("Checking a file.", "commentary"), ("Final answer.", "final_answer")]
    assert messages[0]["id"] != messages[1]["id"]


def test_authored_progress_reaches_chat_but_tools_stay_in_activity(agent):
    from management_portal.execution.event_projection import project_events

    ctx, events, _ = context()
    result = AntigravityBackend().execute(invocation(agent, "progress-signals"), ctx)
    first_answer = next(i for i, event in enumerate(events) if event["method"] == "item/agentMessage/delta")
    live = project_events(events[:first_answer], "execution-test")
    assert [(row["text"], row["phase"]) for row in live["outputs"]] == [
        ("统计文件行数", "commentary"), ("检查文件末行", "commentary"), ("核对行数", "commentary"),
        ("复核统计结果", "commentary")]
    assert any(row["kind"] == "command" and "wc -l sample.txt" in row["content"] for row in live["runtime_details"])
    assert result.output["message"] == "2"
    assert len({row["output_id"] for row in project_events(events, "execution-test")["outputs"]}) == 5


def test_distinct_acp_message_ids_separate_commentary_without_tool_boundary(agent):
    from management_portal.execution.event_projection import project_events

    ctx, events, _ = context()
    result = AntigravityBackend().execute(invocation(agent, "separate-messages"), ctx)
    assert result.output["message"] == "共两行"
    assert [(row["text"], row["phase"]) for row in project_events(events, "execution-test")["outputs"]] == [
        ("核对完成", "commentary"), ("共两行", "final_answer")]


@pytest.mark.parametrize("prompt", ["parallel-tool-error", "parallel-tool-correction", "parallel-tool-empty-result"])
def test_parallel_error_flush_preserves_actual_tool_result_and_immutable_segments(agent, prompt):
    from tests.support.live_trace_support import _turn
    from management_portal.execution.agent_data.data_output_capture import live_tool_segment_id

    store, projector, request, _ = _turn("antigravity")
    ctx, events, state = context()

    def observe(provider, sid, route, event):
        events.append(event)
        projector.observe(provider=provider, backend_route_id=route, backend_session_id=sid,
                          execution_id=request.execution_id, event=event)

    ctx._provider_event_observer = observe
    result = AntigravityBackend().execute(invocation(agent, prompt, sid="thread-native",
                                                    execution=request.execution_id), ctx)
    assert result.output["message"] == prompt
    assert state["phase"] == "completed"
    for call in ("parallel-error", "parallel-command"):
        for method in ("item/started", "item/completed"):
            assert sum(e["method"] == method and e["params"].get("item", {}).get("id") == call for e in events) == 1
    command = store.segment(live_tool_segment_id(request.execution_id, "parallel-command"))
    failure = store.segment(live_tool_segment_id(request.execution_id, "parallel-error"))
    assert command["status"] == "completed"
    assert command["content"]["result"]["aggregatedOutput"] == ("" if prompt == "parallel-tool-empty-result" else "parallel-ok")
    assert failure["status"] == "failed"
    assert "missing address" in str(failure["content"]["result"])
    assert events[-1]["method"] == "turn/completed"


@pytest.mark.parametrize("sid", ["", "existing-session"])
@pytest.mark.parametrize("owner,settings,outcome", [
    (True, {}, "selected"),
    (True, {"permission_preset": ""}, "selected"),
    (True, {"permission_preset": "", "sandbox": "danger-full-access", "sandbox_explicit": True}, "selected"),
    (True, {"permission_preset": "full-access"}, "selected"),
    (True, {"permission_preset": "portal-tools-only"}, "cancelled"),
    (True, {"permission_preset": "", "sandbox": "read-only"}, "cancelled"),
    (True, {"permission_preset": "", "sandbox": "danger-full-access", "approval_policy": "on-request"}, "cancelled"),
    (False, {"permission_preset": ""}, "cancelled"),
    (False, {"permission_preset": "full-access"}, "cancelled"),
])
def test_permissions_are_enforced_in_protocol_not_prompt(agent, sid, owner, settings, outcome):
    from management_portal.execution.providers.antigravity.backend import AntigravityOptions

    turn = invocation(agent, "permission", owner=owner, sid=sid)
    turn.request.runtime_options = AntigravityOptions().native_options(turn.request.runtime_options, settings)
    if sid and outcome == "cancelled":
        with pytest.raises(PermissionError, match="输入未发送"):
            AntigravityBackend().execute(turn, context()[0])
        assert not (agent / "requests.jsonl").exists()
        return
    result = AntigravityBackend().execute(turn, context()[0])
    assert result.output["message"] == outcome
    method = "session/load" if sid else "session/new"
    meta = next(r["params"]["_meta"]["antigravity"] for r in requests(agent) if r["method"] == method)
    assert set(meta) == {"systemPrompt"}


@pytest.mark.parametrize("prompt,allowed", [
    ("permission-mcp", True), ("permission-mcp-dispatch", True), ("permission-mcp-other", False),
    ("permission-mcp-unoffered", False), ("permission-mcp-title-only", False),
    ("permission-mcp-wrong-session", False),
])
def test_portal_only_approves_only_offered_tools_on_new_and_load(agent, prompt, allowed):
    seen = []
    tool = HarnessTool("read_resource", "Read resource", {"type": "object"},
                       lambda args: seen.append(args) or "resource text")
    backend = AntigravityBackend()
    sid = ""
    for _ in range(2):
        result = backend.execute(invocation(agent, prompt, owner=False, sid=sid, tools=[tool]), context()[0])
        sid = result.backend_session_id
        assert result.output["message"] == ("selected:resource text" if allowed else "cancelled")
    assert len(seen) == (2 if allowed else 0)
    frames = [r["params"] for r in requests(agent) if r["method"] in {"session/load", "session/new"}]
    assert all(frame["cwd"] != str(agent) and "additionalDirectories" not in frame for frame in frames)


def test_cancel_delivers_native_cancel_and_suppresses_late_answer(agent):
    cancel = threading.Event()
    timer = threading.Timer(.5, cancel.set)
    timer.start()
    try:
        with pytest.raises(InterruptedError):
            AntigravityBackend().execute(invocation(agent, "wait"), context(cancel.is_set)[0])
    finally:
        timer.cancel()
    assert any(r["method"] == "session/cancel" for r in requests(agent))


def test_disconnect_checkpoint_refuses_to_replay_input(agent):
    inv = invocation(agent, "disconnect")
    ctx, _, state = context()
    with pytest.raises(ProviderOutcomeUnknown) as failure:
        AntigravityBackend().execute(inv, ctx)
    assert failure.value.error_code == "provider_outcome_unknown"
    assert state["phase"] == "prompt_sent"
    assert not any(kind == "provider_input_bound" for kind, _ in state["execution_events"])
    inv.recovery_checkpoint = {"provider_recovery_state": state}
    with pytest.raises(RuntimeError, match="refusing to replay"):
        AntigravityBackend().execute(inv, context()[0])
    assert sum(r["method"] == "session/prompt" for r in requests(agent)) == 1


def test_completed_recovery_preserves_tool_capabilities_without_new_prompt(agent):
    tool = HarnessTool("read_resource", "Read", {"type": "object"}, lambda _: "text")
    inv = invocation(agent, tools=[tool])
    ctx, _, state = context()
    first = AntigravityBackend().execute(inv, ctx)
    inv.recovery_checkpoint = {"provider_recovery_state": state}
    second = AntigravityBackend().execute(inv, context()[0])
    assert second == first
    assert second.available_harness_tool_names == frozenset({"read_resource"})
    assert sum(r["method"] == "session/prompt" for r in requests(agent)) == 1


def test_stale_interrupt_cannot_cancel_a_later_turn_in_same_session(agent):
    backend = AntigravityBackend()
    inv = invocation(agent, "wait", sid="google-session-1", execution="current-turn")
    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(backend.execute, inv, context()[0])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if (agent / "requests.jsonl").exists() and any(r["method"] == "session/prompt" for r in requests(agent)):
                break
            time.sleep(.01)
        else:
            pytest.fail("Native prompt did not start")
        args = dict(backend_session_id="google-session-1", backend_route_id="one", runtime_options={})
        assert not backend.interrupt(turn_id="previous-turn", **args)
        assert not any(r["method"] == "session/cancel" for r in requests(agent))
        assert backend.interrupt(turn_id="current-turn", **args)
        with pytest.raises(InterruptedError):
            running.result(timeout=5)


def test_native_file_edit_is_recorded_as_a_turn_artifact(agent):
    ctx, events, _ = context()
    AntigravityBackend().execute(invocation(agent, "file-edit"), ctx)
    edits = [e["params"]["item"] for e in events if e["method"] == "item/completed"
             and e["params"]["item"].get("tool") == "edit"]
    assert edits[0]["arguments"] == {"file_path": "file.txt", "old_string": "old", "new_string": "new", "replace_all": False}
    artifacts = [e["params"]["item"] for e in events if e["method"] == "item/completed"
                 and e["params"]["item"].get("type") == "turnArtifacts"]
    assert "-old" in artifacts[0]["artifacts"]["diff"] and "+new" in artifacts[0]["artifacts"]["diff"]
    assert events[-1]["method"] == "turn/completed"


@pytest.mark.parametrize("error_name", ["ExecutionClaimOwnershipLost", "ExecutionServiceUnavailable", "ExecutionResponseUnknown"])
def test_execution_control_errors_cross_acp_reader_unchanged(agent, error_name):
    from management_portal.execution import transport
    failure = getattr(transport, error_name)("control plane unavailable")
    def failed_observer(params):
        if params["update"]["sessionUpdate"] != "available_commands_update":
            raise failure
    with AcpClient([sys.executable, str(FAKE)], env={"GEMINI_HOME": str(agent)}, on_update=failed_observer) as client:
        client.initialize()
        client.call("session/new", {"cwd": str(agent), "mcpServers": []})
        with pytest.raises(type(failure)) as caught:
            client.call("session/prompt", {"sessionId": "google-session-1", "prompt": [{"type": "text", "text": "hello"}]})
        assert caught.value is failure
        with pytest.raises(type(failure)):
            client.call("session/new", {})


@pytest.mark.parametrize("login_mode", ["1", "terminal"])
def test_ordinary_request_never_waits_for_interactive_login(agent, login_mode):
    with AcpClient([sys.executable, str(FAKE)], env={"GEMINI_HOME": str(agent), "FAKE_LOGIN": login_mode}) as client:
        client.initialize()
        with pytest.raises(AuthenticationRequired):
            client.call("authenticate", {"methodId": "oauth-personal"})


@pytest.mark.parametrize("authenticated", [False, True])
def test_account_monitor_records_native_login_instead_of_runtime_availability(agent, monkeypatch, authenticated):
    from management_portal.execution.accounts import registrations as account_registrations
    from management_portal.execution.accounts.adapters import AntigravityAccounts
    from management_portal.execution.accounts.monitor import AccountMonitor
    from management_portal.execution.accounts.accounts import ExecutionAccounts
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS

    monkeypatch.setattr(account_registrations, "registrations", lambda provider: [{
        "account_id": "antigravity_one", "route_id": "one", "kind": "subscription_login",
        "config": {}, "max_concurrency": 4}])
    monkeypatch.setattr(accounts, "environment", lambda account: {
        "GEMINI_HOME": str(agent), **({} if authenticated else {"FAKE_LOGIN": "1"})})
    adapter = AntigravityAccounts()
    assert AGENT_PROVIDERS["antigravity"].account_adapter == "AntigravityAccounts"
    collection = ExecutionAccounts((adapter,))
    store = mock.Mock()
    monitor = AccountMonitor(collection, mock.Mock(), usage_store=mock.Mock(), login_state_store=store)
    monitor.refresh_account(collection.get("antigravity_one"))
    call = store.observe.call_args
    assert call.args == ("antigravity_one", "logged_in" if authenticated else "logged_out")
    assert call.kwargs["observed_at"].tzinfo is not None


def test_account_observation_failure_does_not_invent_login_state(monkeypatch):
    from management_portal.execution.accounts.adapters import AntigravityAccounts
    adapter = object.__new__(AntigravityAccounts)
    monkeypatch.setattr(accounts, "observe_account", mock.Mock(side_effect=ValueError("status unavailable")))
    with pytest.raises(ValueError, match="status unavailable"):
        adapter.observe(SimpleNamespace(account_id="antigravity_one"))


def test_catalog_discovery_never_queries_usage_or_opens_resident_history(agent):
    accounts.discover_catalog("antigravity_one")
    calls = requests(agent)
    methods = [row["method"] for row in calls]
    assert methods[:3] == ["initialize", "authenticate", "session/new"]
    assert methods[3:] in ([], ["session/close"])
    assert calls[2]["params"]["mcpServers"] == []
    assert accounts.catalog("one")["models"] == ["gemini-test"]


def test_account_quota_uses_native_command_without_model_tools_or_resident_history(agent):
    from datetime import datetime, timezone
    sample = accounts.observe_account("antigravity_one")
    assert sample["login_observation"] == "logged_in"
    assert sample["status"] == "ok"
    assert sample['refresh_cards']['available_count'] == 0
    assert sample['refresh_cards']['basis'] == 'native_field_absent_as_zero'
    assert sample['refresh_cards']['cards'] == []
    assert sample['refresh_cards']['observed_at'] == datetime.fromtimestamp(sample['rate_limits'][0]['observed_at'], timezone.utc).isoformat()
    from management_portal.execution.accounts.observation_store import evidence
    assert evidence(sample)['refresh_cards']['basis'] == 'native_field_absent_as_zero'
    assert [w["remaining_percent"] for w in sample["rate_limits"]] == [73, 91]
    assert sample["rate_limits"][0]["resets_at"] == datetime(2026, 11, 1, 8, 30, tzinfo=timezone.utc).timestamp()
    assert sample["rate_limits"][0]["label"] == "Gemini Models · Five Hour Limit"
    calls = requests(agent)
    assert [c["method"] for c in calls] == ["initialize", "authenticate", "session/new", "session/prompt"]
    assert calls[2]["params"]["mcpServers"] == []
    assert "_meta" not in calls[2]["params"]
    assert calls[3]["params"]["prompt"] == [{"type": "text", "text": "/usage"}]


@pytest.mark.parametrize('empty_load', [False, True])
def test_quota_reuses_its_native_session_and_updates_catalog(agent, monkeypatch, empty_load):
    if empty_load:
        monkeypatch.setattr(accounts, 'environment', lambda _: {'GEMINI_HOME': str(agent), 'FAKE_EMPTY_LOAD': '1'})
    assert accounts.observe_account("antigravity_one")["status"] == "ok"
    assert accounts.observe_account("antigravity_one")["status"] == "ok"
    calls = requests(agent)
    assert len([c for c in calls if c['method'] == 'session/new']) == 1
    assert len([c for c in calls if c['method'] == 'session/load']) == 1
    assert accounts.catalog('one')['models'] == ['gemini-test']


@pytest.mark.parametrize("setting,code,prompted", [
    ("FAKE_USAGE_FAIL", "quota_unavailable", True), ("FAKE_NO_USAGE", "quota_unsupported", False)])
def test_quota_failure_retains_auth_without_exposing_errors_or_falling_back_to_llm(agent, monkeypatch, setting, code, prompted):
    monkeypatch.setattr(accounts, "environment", lambda _: {"GEMINI_HOME": str(agent), setting: "1"})
    sample = accounts.observe_account("antigravity_one")
    assert sample["login_observation"] == "logged_in"
    assert sample["error_code"] == code
    assert 'refresh_cards' not in sample  # Failure cannot manufacture a zero.
    assert sample["rate_limits"] == []
    assert "secret" not in json.dumps(sample)
    assert any(c["method"] == "session/prompt" for c in requests(agent)) is prompted


def test_quota_parser_does_not_invent_percentages_for_unknown_units_disabled_or_malformed_data():
    report = ("### Quota Limits\n- **Gemini**\n"
              "  - **Daily:** 0% remaining (resets invalid)\n"
              "  - **Weekly:** 100% remaining\n"
              "  - **Unused:** Disabled\n"
              "  - **Absolute:** 1,200 units remaining\n"
              "  - **Broken:** 101% remaining\n"
              "### Token Usage\n  - **Tokens:** 90% remaining\n")
    windows = accounts.quota_windows(report, 123)
    assert [w["remaining_percent"] for w in windows] == [0, 100, None, None]
    assert all(w["resets_at"] is None and w["observed_at"] == 123 for w in windows)
    assert accounts.quota_windows("### Quota Limits\n- Unable to retrieve quota status (secret)", 1) == []


def test_login_diagnostics_only_expose_known_failure_categories():
    from management_portal.execution.providers.antigravity_client import login_failure_reason, LOGIN_FAILURES
    from management_portal.execution.accounts.login import LoginOutputParser
    reason = login_failure_reason("Onboarding failed: User is ineligible for free-tier. access_token=secret")
    assert reason == "account_ineligible"
    parser = LoginOutputParser("antigravity")
    parser.feed("ANTIGRAVITY_LOGIN_ERROR:" + reason + "\n")
    assert parser.error == LOGIN_FAILURES[reason]
    assert "secret" not in parser.error
    parser.feed("ANTIGRAVITY_LOGIN_ERROR:secret-token\n")
    assert parser.error == ""
    assert login_failure_reason("access_token=secret") == ""


def test_callback_relay_accepts_only_its_google_loopback_and_state():
    auth = "https://accounts.google.com/o/oauth2/auth?state=right&redirect_uri=http%3A%2F%2Flocalhost%3A23456%2F"
    with mock.patch.object(accounts, "build_opener") as opener:
        accounts.complete_loopback_login(auth, "http://localhost:23456/?state=right&code=secret")
        assert opener.return_value.open.call_count == 1
        for invalid in ["http://localhost:23457/?state=right&code=x", "http://localhost:23456/?state=wrong&code=x",
                        "https://example.com/?state=right&code=x", "http://localhost:23456/other?state=right"]:
            with pytest.raises(ValueError):
                accounts.complete_loopback_login(auth, invalid)
        assert opener.return_value.open.call_count == 1


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_account_environment_and_login_parser_are_isolated(monkeypatch, tmp_path, platform):
    from management_portal.execution.accounts import login as login
    monkeypatch.setattr("management_portal.execution.accounts.login_environment.account_home", lambda p, a: tmp_path / a)
    monkeypatch.setattr(login.sys, "platform", platform)
    monkeypatch.setenv("GEMINI_API_KEY", "must-not-leak")
    monkeypatch.setenv("AGY_ACP_FORCE_FILE_STORAGE", "0")
    env = login.local_login_environment("antigravity", "antigravity_one")
    second = accounts.environment("antigravity_two")
    assert env["GEMINI_HOME"] == str(tmp_path / "antigravity_one")
    assert second["GEMINI_HOME"] == str(tmp_path / "antigravity_two")
    assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == second["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
    assert "GEMINI_API_KEY" not in env and "CLAUDE_CONFIG_DIR" not in env
    parser = login.LoginOutputParser("antigravity")
    _, url = parser.feed("https://accounts.google.com/o/oauth2/auth?state=123\n")
    assert url.endswith("state=123")
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    login_op = AGENT_PROVIDERS["antigravity"].account_operations["login"]
    assert login_op.authorization_kind == "authorization_code"
    assert login_op.authorization_prompt(url + "&redirect_uri=https%3A%2F%2Fantigravity.google%2Fcallback")[0] == "authorization_code"
    assert login_op.authorization_prompt(url + "&redirect_uri=http%3A%2F%2Flocalhost%3A5000")[0] == "callback_url"


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
@pytest.mark.parametrize("version", ["1.5.18", "1.5.19"])
def test_installer_verifies_official_cli_before_activation(monkeypatch, tmp_path, platform, version):
    payload = b"official executable"
    archive = io.BytesIO()
    if platform == "win32":
        archive.write(payload)
        url = "https://example.test/agy.exe"
    else:
        with tarfile.open(fileobj=archive, mode="w:gz") as bundle:
            member = tarfile.TarInfo("antigravity")
            member.size = len(payload)
            bundle.addfile(member, io.BytesIO(payload))
        url = "https://example.test/agy.tar.gz"
    data = archive.getvalue()
    release = {"version": version, "url": url, "sha512": hashlib.sha512(data).hexdigest()}
    monkeypatch.setattr(runtime, "latest_distribution", lambda: release)
    monkeypatch.setattr(runtime, "distribution", lambda: release)
    monkeypatch.setattr(runtime.updates, "RUNTIMES", tmp_path)
    monkeypatch.setattr(runtime, "urlopen", lambda *a, **k: io.BytesIO(data))
    monkeypatch.setattr(runtime.sys, "platform", platform)
    provider = runtime.AntigravityRuntime()
    target = tmp_path / f"antigravity-cli-{provider.version_label((version,))}"
    monkeypatch.setattr(runtime.AntigravityRuntime, "link", lambda self: target)
    with mock.patch('management_portal.execution.providers.antigravity_client.AcpClient') as client:
        handshake = client.return_value.__enter__.return_value.initialize
        handshake.return_value = {"agentInfo": {"version": "1.5.17"}}
        with pytest.raises(runtime.updates.PreparationError):
            provider.stage((version,))
        assert provider.installed() == ("0",)
        handshake.return_value = {"agentInfo": {"version": version}, "agentCapabilities": {"loadSession": True, "mcpCapabilities": {"http": True}}}
        with pytest.raises(runtime.updates.PreparationError):
            provider.stage((version,))
        handshake.return_value["agentCapabilities"]["sessionCapabilities"] = {"close": {}}
        assert provider.stage(provider.available()) == target
        assert client.call_args.args[0][1:3] == ["acp", "--process-per-session"]
        assert "GEMINI_API_KEY" not in client.call_args.kwargs["env"]
    assert provider.installed() == (version,)
    env = {"HOME": str(tmp_path), "GEMINI_HOME": str(tmp_path / "account")}
    assert runtime.command(env) == [str(runtime.binary_path(target)), "acp", "--process-per-session",
                                    "--gemini-dir", "account", "--app-data-dir", "antigravity-acp"]
    binary = runtime.binary_path(target)
    if os.name == "posix":
        assert not (target.stat().st_mode & 0o222 or binary.stat().st_mode & 0o222)
        if os.geteuid() != 0:
            with pytest.raises(PermissionError):
                binary.rename(target / "agy.123.old")
        # The integrity check must also reject damage by a privileged writer.
        binary.chmod(0o755)
    binary.write_bytes(b"other build")
    with pytest.raises(runtime.NativeAgentUnavailable):
        runtime.command(env)
    release["sha512"] = "0" * 128
    with pytest.raises(ValueError, match="checksum"):
        provider.stage((version,))


def test_legacy_installation_cannot_be_selected(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime.AntigravityRuntime, "link", lambda self: tmp_path)
    (tmp_path / "distribution.json").write_text('{"version":"1.5.2","cmd":"agy_acp_server.par"}')
    (tmp_path / ".portal-validated").touch()
    with pytest.raises(runtime.NativeAgentUnavailable, match="1.5.18"):
        runtime.command({})
    with pytest.raises(ValueError, match="1.5.18"):
        runtime.AntigravityRuntime().stage(("1.5.17",))


def _varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _step_blob(*, uncached, cached, output, thinking, response):
    usage = (
        b"\x10" + _varint(uncached)
        + b"\x18" + _varint(output)
        + b"\x28" + _varint(cached)
        + b"\x48" + _varint(thinking)
        + b"\x50" + _varint(response)
    )
    chat_model = b"\x22" + _varint(len(usage)) + usage
    return b"\x0a" + _varint(len(chat_model)) + chat_model


def test_multi_step_turn_separates_turn_sum_from_context_window_usage(agent):
    from management_portal.society_service.resident.domain_common import execution_token_usage_contract

    conv_dir = agent / "antigravity-acp" / "conversations"
    conv_dir.mkdir(parents=True, exist_ok=True)
    db_path = conv_dir / "google-session-1.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER, step_payload BLOB)")
        conn.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB, size INTEGER)")
        # Prior turn step (idx=0) must not be summed into the new turn.
        conn.execute("INSERT INTO gen_metadata VALUES (0, ?, 0)",
                     (_step_blob(uncached=5000, cached=10000, output=200, thinking=50, response=150),))
        conn.commit()

    ctx, events, state = context()
    # Simulate the Go harness writing two new steps (idx=1, idx=2) during the turn before usage_update.
    orig_observe = ctx.observe_context_usage
    with sqlite3.connect(db_path) as conn:
        conn.execute("INSERT INTO gen_metadata VALUES (1, ?, 0)",
                     (_step_blob(uncached=2000, cached=15000, output=300, thinking=100, response=200),))
        conn.execute("INSERT INTO gen_metadata VALUES (2, ?, 0)",
                     (_step_blob(uncached=2277, cached=150489, output=2958, thinking=2385, response=573),))
        conn.commit()

    # Pass start_idx=0 by intercepting _read_steps on the initial pre-prompt call only.
    from management_portal.execution.providers.antigravity import cli_backend as backend_mod
    real_read = backend_mod._read_steps
    calls = []
    defread = lambda env, sid, after_idx=-1: (calls.append(after_idx), (0, []) if len(calls) == 1 else real_read(env, sid, after_idx))[1]
    with mock.patch.object(backend_mod, "_read_steps", side_effect=defread):
        result = AntigravityBackend().execute(invocation(agent, sid="google-session-1"), ctx)

    assert result.usage == {
        "last": {
            "inputTokens": 169766,
            "cachedInputTokens": 165489,
            "outputTokens": 3258,
            "reasoningOutputTokens": 2485,
            "totalTokens": 173024,
        },
        "context": {
            "inputTokens": 152766,
            "cachedInputTokens": 150489,
            "outputTokens": 2958,
            "reasoningOutputTokens": 2385,
            "totalTokens": 155724,
        },
        "modelContextWindow": 1000,
    }
    assert state["context"] == {
        "input_tokens": 152766,
        "cached_input_tokens": 150489,
        "output_tokens": 2958,
        "reasoning_output_tokens": 2385,
        "total_tokens": 155724,
    }
    assert state["window"] == 1000
    contract = execution_token_usage_contract(result.usage)
    assert contract["turn_usage"]["total_tokens"] == 173024
    assert contract["context_usage"]["input_tokens"] == 152766
    assert contract["context_usage"]["total_tokens"] == 155724
    assert contract["model_context_window"] == 1000


@pytest.mark.parametrize("session_id", ["", "existing-cli-session"])
def test_cli_1518_session_uses_cached_login_and_advertised_options(agent, monkeypatch, session_id):
    from management_portal.execution.providers.antigravity import cli_backend as backend

    monkeypatch.setattr(accounts, "environment", lambda account: {
        "GEMINI_HOME": str(agent), "FAKE_ORCHESTRATOR_MODEL": "other-model",
    })
    inv = invocation(agent, sid=session_id)
    inv.request.operation = "create"
    inv.request.runtime_options["model"] = "other-model"
    result = AntigravityBackend().execute(inv, context()[0])
    rows = requests(agent)
    assert [r["method"] for r in rows] == [
        "initialize", "session/load" if session_id else "session/new", "session/set_config_option", "session/close",
    ]
    assert rows[1]["params"]["_meta"] == {"antigravity": {"systemPrompt": {"append": "All Portal rules"}}}
    assert rows[2]["params"] == {"sessionId": result.backend_session_id, "configId": "model", "value": "other-model"}


def _checkpoint_database(root, sid):
    directory = root / "antigravity-acp" / "conversations"
    directory.mkdir(parents=True)
    path = directory / f"{sid}.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER, step_payload BLOB)")
    return path


def _checkpoint_payload(seconds, summary):
    def field(number, data):
        return _varint(number * 8 + 2) + _varint(len(data)) + data

    timestamp = b"\x08" + _varint(seconds)
    return field(5, field(1, timestamp)) + field(30, field(5, summary.encode()))


def _append_native_rows(path, rows):
    with sqlite3.connect(path) as db:
        db.executemany("INSERT INTO steps VALUES (?,?,?,?)", rows)


@pytest.mark.parametrize("advertised,new_checkpoint", [(False, False), (True, False), (True, True)])
def test_compact_requires_advertisement_and_new_native_summary(agent, monkeypatch, advertised, new_checkpoint):
    if advertised:
        monkeypatch.setattr(accounts, "environment", lambda account: {"GEMINI_HOME": str(agent), "FAKE_COMPACT": "1"})
    sid = "compact-session"
    path = _checkpoint_database(agent, sid)
    _append_native_rows(path, [(2, 23, 3, _checkpoint_payload(100, "before"))])
    original = AcpClient.call

    def call(client, method, params, **kwargs):
        result = original(client, method, params, **kwargs)
        if method == "session/prompt" and new_checkpoint:
            _append_native_rows(path, [(5, 23, 3, _checkpoint_payload(120, "after"))])
        return result

    monkeypatch.setattr(AcpClient, "call", call)
    request = invocation(agent, "ordinary prompt", sid=sid)
    request.request.operation = "compact"
    ctx, _, state = context()
    recorder = mock.Mock()
    ctx._compaction_observer = recorder
    if advertised and new_checkpoint:
        result = AntigravityBackend().execute(request, ctx)
        assert result.output["compacted"] and result.backend_session_id == sid
        assert recorder.call_args.kwargs["provider_compaction_ref"] == sid + ":checkpoint:5"
        assert state["phase"] == "completed"
    else:
        with pytest.raises((ValueError, RuntimeError), match="did not advertise|did not commit"):
            AntigravityBackend().execute(request, ctx)
        recorder.assert_not_called()
    prompts = [req["params"]["prompt"] for req in requests(agent) if req["method"] == "session/prompt"]
    assert prompts == ([[{"type": "text", "text": "/compact"}]] if advertised else [])


def test_unreadable_checkpoint_boundary_precedes_prompt_delivery(agent):
    path = _checkpoint_database(agent, "unreadable-session")
    path.write_bytes(b"invalid SQLite database")
    ctx, _, state = context()
    with pytest.raises(RuntimeError, match="step boundary unavailable"):
        AntigravityBackend().execute(invocation(agent, sid="unreadable-session"), ctx)
    assert "phase" not in state
    assert "session/prompt" not in [item["method"] for item in requests(agent)]


@pytest.mark.parametrize("disconnect", [False, True])
def test_turn_records_committed_checkpoints_in_trace_order(agent, monkeypatch, disconnect):
    from datetime import datetime, timezone

    from management_portal.execution.agent_data.data_session_capture import persist_provider_compaction
    from management_portal.execution.agent_data.data_store import AgentDataStore
    from management_portal.execution.providers.antigravity_client import AcpTransportError

    sid = "automatic-checkpoint"
    path = _checkpoint_database(agent, sid)
    _append_native_rows(path, [(3, 23, 3, _checkpoint_payload(90, "previous turn"))])
    agent_id = "resident_antigravity_checkpoint"
    store = AgentDataStore()
    request = invocation(agent, sid=sid)
    execution_id = request.request.execution_id
    session = store.ensure_provider_session(provider="antigravity", backend_route_id="one",
                                           backend_session_id=sid, agent_id=agent_id, actor_ref="portal")
    session_ref = session["provider_session_ref"]
    store.begin_execution(execution_id=execution_id, agent_id=agent_id, actor_ref="portal",
                          provider="antigravity", started_at="1970-01-01T00:01:40Z")
    store.bind_execution_provider_session(execution_id, provider_session_ref=session_ref)
    original_segments = ["before", "between", "after"]
    for segment, seconds in zip(original_segments, (100, 200, 300)):
        time = datetime.fromtimestamp(seconds, timezone.utc).isoformat()
        store.put_segment(segment_id=segment, segment_type="model", content=segment, started_at=time,
                          finished_at=time, created_by_agent_id=agent_id, execution_id=execution_id)
    store.append_agent_segments(agent_id, original_segments, actor_ref="portal")

    ctx = context()[0]
    recorded = []

    def record(provider, observed_sid, route, content, created_at, **kwargs):
        assert (observed_sid, route) == (sid, "one")
        identity, created = persist_provider_compaction(
            store, provider_session_ref=session_ref, agent_id=agent_id, operation_id=execution_id,
            actor_ref="portal", provider=provider, content=content, created_at=created_at, **kwargs)
        assert created
        recorded.append((kwargs["provider_compaction_ref"], identity))

    ctx._compaction_observer = record
    original = AcpClient.call

    def call(client, method, params, **kwargs):
        if method == "session/prompt":
            # The usage update observes the first summary. Settlement must
            # collect the second one even if the transport subsequently fails.
            _append_native_rows(path, [(4, 23, 5, b""), (5, 23, 3, _checkpoint_payload(150, "summary"))])
        result = original(client, method, params, **kwargs)
        if method == "session/prompt":
            _append_native_rows(path, [(6, 23, 3, _checkpoint_payload(250, "summary"))])
            if disconnect:
                raise AcpTransportError(-1, "disconnected")
        return result

    monkeypatch.setattr(AcpClient, "call", call)
    if disconnect:
        with pytest.raises(ProviderOutcomeUnknown):
            AntigravityBackend().execute(request, ctx)
    else:
        AntigravityBackend().execute(request, ctx)
    assert [ref for ref, _ in recorded] == [sid + ":checkpoint:5", sid + ":checkpoint:6"]
    first, second = (identity for _, identity in recorded)
    assert store.sequence_segment_ids(store.trace_sequence_id(agent_id)) == ["before", first, "between", second, "after"]
    assert store.session_context_ids(session_ref, agent_id=agent_id) == [second, "after"]


def test_unbound_session_cannot_compact(agent):
    request = invocation(agent)
    request.request.operation = "compact"
    with pytest.raises(ValueError, match="existing Antigravity CLI session"):
        AntigravityBackend().execute(request, context()[0])
    assert not (agent / "requests.jsonl").exists()


def test_usage_observer_loads_registered_login_environment(monkeypatch, tmp_path):
    from management_portal.execution.providers import antigravity_accounts
    from management_portal.execution.accounts import login as account_login

    monkeypatch.setattr("management_portal.execution.accounts.login_environment.account_home", lambda provider, account_id: tmp_path / account_id)
    env = antigravity_accounts.environment("antigravity_one")
    assert env["GEMINI_HOME"] == str(tmp_path / "antigravity_one")
    assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"


def test_quota_replaces_missing_observer_session(agent, monkeypatch):
    assert accounts.observe_account("antigravity_one")["status"] == "ok"
    original = accounts.AcpClient.call
    loads = []

    def call(client, method, params, **kwargs):
        if method == "session/load":
            loads.append(params["sessionId"])
            if len(loads) == 1:
                raise accounts.AcpError(-32002, "Resource not found")
        return original(client, method, params, **kwargs)

    monkeypatch.setattr(accounts.AcpClient, "call", call)
    for _ in range(2):
        assert accounts.observe_account("antigravity_one")["status"] == "ok"
    assert len(loads) == 2
    assert sum(row["method"] == "session/new" for row in requests(agent)) == 2


def test_quota_prefers_native_usage_json_over_formatted_acp(agent, monkeypatch):
    from management_portal.execution.accounts import observation

    profile = agent / "antigravity-acp"
    profile.mkdir(exist_ok=True)
    (profile / "antigravity-oauth-token").touch()
    summary = {"groups": [{"name": "Gemini Models", "buckets": [
        {"name": "Weekly Limit Remaining", "remaining_fraction": 0.67},
        {"name": "Five Hour Limit Remaining", "remaining_fraction": 0,
         "reset_time": "2026-12-20T09:00:00+08:00"},
        {"name": "Disabled"}, {"name": "Invalid", "remaining_fraction": 2}]}]}
    probe = mock.Mock(side_effect=[
        SimpleNamespace(stdout=b"", stderr=b"  usage   Show account quota usage\n"),
        SimpleNamespace(returncode=0, stdout=json.dumps(summary))])
    monkeypatch.setattr(observation, "login_status", probe)
    sample = accounts.observe_account("antigravity_one")
    assert probe.call_args.args[0][1:] == ["usage", "--json"]
    assert sample["status"] == "ok"
    assert [w["remaining_percent"] for w in sample["rate_limits"]] == [67, 0]
    assert sample["rate_limits"][1]["id"] == "Gemini Models/Five Hour Limit Remaining"
    assert sample["rate_limits"][1]["resets_at"] == 1797728400
    assert all(call["method"] != "session/prompt" for call in requests(agent))


def test_quota_summary_uses_reported_buckets_when_usage_is_absent(agent, monkeypatch):
    monkeypatch.setattr(accounts, "environment", lambda _: {"GEMINI_HOME": str(agent), "FAKE_NO_USAGE": "1"})
    summary = {"groups": [{"displayName": "Claude and GPT models", "buckets": [
        {"displayName": "Weekly", "remainingFraction": 0.97, "resetTime": "2026-11-28T00:00:00Z"},
        {"displayName": "Five Hour", "remainingFraction": 0}, {"displayName": "Unknown"}]}]}
    monkeypatch.setattr(accounts, "_quota_summary", lambda env, version: summary)
    sample = accounts.observe_account("antigravity_one")
    assert sample["status"] == "ok" and sample["login_observation"] == "logged_in"
    assert [w["remaining_percent"] for w in sample["rate_limits"]] == [97, 0]
    assert sample["rate_limits"][1]["resets_at"] is None
    assert all(call["method"] != "session/prompt" for call in requests(agent))

@pytest.mark.parametrize("mode", ["tool-only-end", "empty-end"])
def test_missing_reply_ends_execution_before_same_session_continuation(agent, mode):
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    from management_portal.execution.continuation_policy import successor_request

    request = ExecutionRequest.new(actor="sample_admin", provider="antigravity", service_type="agent_session",
                                   operation="turn", prompt=mode,
                                   session=SessionOptions(mode="persistent", binding_id="resident:one"))
    backend = AntigravityBackend()
    ctx, events, _ = context()
    with pytest.raises(ProviderTurnEnded) as ended:
        backend.execute(invocation(agent, mode, execution=request.execution_id), ctx)
    messages = [e["params"]["item"] for e in events if e["method"] == "item/completed"
                and e["params"]["item"]["type"] == "agentMessage"]
    assert [(m["text"], m["phase"]) for m in messages] == (
        [("Checking.", "commentary")] if mode == "tool-only-end" else [])
    assert ended.value.error_details["reason"] == "missing_final_response"
    assert ended.value.error_details["input_received"] is True
    prompts = [r["params"] for r in requests(agent) if r["method"] == "session/prompt"]
    assert len(prompts) == 1
    successor = successor_request(request, ended.value.error_details)
    assert successor.execution_id != request.execution_id
    assert successor.session == request.session
    assert successor.prompt == "continue"
    sid = prompts[0]["sessionId"]
    result = backend.execute(invocation(agent, successor.prompt, sid=sid, execution=successor.execution_id), context()[0])
    assert result.backend_session_id == sid
    assert result.output["message"] == "continue"


def test_google_verification_link_is_scoped_to_the_native_challenge(tmp_path):
    from management_portal.execution.providers.antigravity.history import verification_url

    def field(k, data):
        return _varint(k * 8 + 2) + _varint(len(data)) + data

    directory = tmp_path / "antigravity-acp" / "conversations"
    directory.mkdir(parents=True)
    link = ("https://accounts.google.com/v3/signin/continue?plt=synthetic&authuser="
            "&continue=https://developers.google.com/gemini-code-assist/auth/auth_success_gemini")
    with sqlite3.connect(directory / "test.db") as db:
        db.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER, step_payload BLOB)")
        for url in [link, link.replace("accounts.google.com", "example.org"), link.replace("developers.google.com", "example.org")]:
            info = json.dumps({"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "VALIDATION_REQUIRED",
                               "metadata": {"validation_url": url}}).encode()
            report = field(2, b"PERMISSION_DENIED (code 403): Verify your account to continue.") + field(10, info)
            db.execute("INSERT INTO steps(step_type,status,step_payload) VALUES(17,3,?)", (field(24, field(3, report)),))
            db.commit()
            assert verification_url(tmp_path, "test") == (link if url == link else "")


@pytest.mark.parametrize("new_error", ["quota", "generation", "report", "delayed", "stale", "verify", "resident", "repeated"])
def test_only_current_native_error_overrides_acp_final(agent, monkeypatch, new_error):

    store = agent / "antigravity-acp" / "conversations"
    store.mkdir(parents=True)
    sid = "google-session-1"
    detail = b"INVALID_ARGUMENT (code 400): sensitive provider data"
    public_400 = bytes([18, len(detail)]) + detail
    report = bytes([26, len(public_400)]) + public_400
    error = bytes([194, 1, len(report)]) + report
    with sqlite3.connect(store / f"{sid}.db") as db:
        db.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER, step_payload BLOB)")
        db.execute("INSERT INTO steps VALUES (4, 17, 3, ?)", (error,))
    original = AcpClient.call

    def commit_error():
        with sqlite3.connect(store / f"{sid}.db") as db:
            db.execute("INSERT INTO steps VALUES (5, 17, 3, ?)", (error,))

    def call(client, method, params, **kwargs):
        result = original(client, method, params, **kwargs)
        if method != "session/prompt":
            return result
        if new_error in {"report", "resident", "repeated"}:
            commit_error()
        elif new_error == "delayed":
            from management_portal.execution.providers.antigravity import cli_backend
            from types import SimpleNamespace
            monkeypatch.setattr(cli_backend, "time", SimpleNamespace(sleep=lambda _: commit_error()))
        elif new_error == "generation":
            details = public_400 + b"\x38\x90\x03"
            payload = bytes([250, 1, len(details)]) + details
            with sqlite3.connect(store / f"{sid}.db") as db:
                db.execute("INSERT INTO steps VALUES (5, 15, 7, ?)", (payload,))
        elif new_error in {"quota", "verify"}:
            with sqlite3.connect(store / f"{sid}.db") as db:
                detail = b"RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 85h35m0s."
                if new_error == "verify":
                    detail = b"PERMISSION_DENIED (code 403): Verify your account to continue."
                public = bytes([18, len(detail)]) + detail
                report = bytes([26, len(public)]) + public
                payload = bytes([194, 1, len(report)]) + report
                db.execute("INSERT INTO steps VALUES (5, 17, 3, ?)", (payload,))
        return result

    monkeypatch.setattr(AcpClient, "call", call)
    warning = "⚠ INVALID_ARGUMENT (code 400): Request contains an invalid argument."
    backend = AntigravityBackend()
    if new_error == "quota":
        with pytest.raises(RuntimeError, match=r"account quota exhausted .*429.*85h35m0s"):
            backend.execute(invocation(agent, warning, sid=sid), context()[0])
    elif new_error == "verify":
        with pytest.raises(RuntimeError, match="Google account verification") as exc:
            backend.execute(invocation(agent, warning, sid=sid), context()[0])
        assert exc.value.error_code == "google_verification_required"
        assert exc.value.error_details["verification_session"] == sid
    elif new_error in {"resident", "repeated"}:
        from management_portal.execution.providers.antigravity.history import continuation_key
        turn = invocation(agent, warning, sid=sid)
        turn.request.metadata = {"business_type": "resident"}
        key = continuation_key(sid, "one", "gemini-test")
        if new_error == "repeated":
            turn.request.runtime_options["execution_continuation"] = {
                "reason": "antigravity_bad_request", "continuation_key": key}
        with pytest.raises(RuntimeError) as exc:
            backend.execute(turn, context()[0])
        details = exc.value.error_details
        if new_error == "repeated":
            assert exc.value.error_code == "provider_bad_request"
        else:
            assert exc.value.error_code == "provider_turn_ended"
            assert details["reason"] == "antigravity_bad_request"
            assert details["continuation_key"] == key and details["input_received"] and details["tools_started"]
            assert "HTTP 400" in details["diagnostic"] and "sensitive" not in str(details)
    elif new_error != "stale":
        with pytest.raises(RuntimeError, match=r"INVALID_ARGUMENT .*HTTP 400") as exc:
            backend.execute(invocation(agent, warning, sid=sid), context()[0])
        assert "sensitive provider data" not in str(exc.value)
        assert exc.value.error_code == "provider_bad_request"
        assert exc.value.error_details == {"retryable": False, "tools_started": True}
    else:
        result = backend.execute(invocation(agent, warning, sid=sid), context()[0])
        assert result.output["message"] == warning
    assert sum(r["method"] == "session/prompt" for r in requests(agent)) == 1



@pytest.mark.parametrize("matched", [True, False])
def test_bad_request_continuation_requires_original_session(agent, matched):
    from management_portal.execution.providers.antigravity.history import continuation_key
    turn = invocation(agent, "continue", sid="google-session-1")
    turn.request.runtime_options["execution_continuation"] = {
        "reason": "antigravity_bad_request",
        "continuation_key": continuation_key("google-session-1" if matched else "other", "one", "gemini-test")}
    if matched:
        AntigravityBackend().execute(turn, context()[0])
        assert sum(r["method"] == "session/prompt" for r in requests(agent)) == 1
    else:
        with pytest.raises(RuntimeError, match="已停止自动续做"):
            AntigravityBackend().execute(turn, context()[0])
        assert not (agent / "requests.jsonl").exists()
