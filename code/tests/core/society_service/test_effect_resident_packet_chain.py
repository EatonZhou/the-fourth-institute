"""A Resident packet starts a new path and carries its explicit business input.

:module: resident.identity
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from management_portal.society_service.lineage import domain as lineage_domain
from tests.support import society_service_test_support as lineage_test_support
from tests.support.lineage_program_runtime_integration_test_support import ACTOR, runtime_store

ROUTER = "resident_aaaaaaaaaaaa"
MEMBER = "resident_bbbbbbbbbbbb"
ASK = '''asked=$(DeliverMessage resident_id="${arguments.router}" message="请选择成员：${event.payload.prompt}" business_ref="family-route/demo")
output request_message_id="${asked.message_id}"'''
RELAY = '''DeliverMessage resident_id="${packet.message.data.target}" message="${packet.message.data.prompt}"
output target="${packet.message.data.target}" confidence="${packet.message.data.confidence}" reason="${packet.message.text}"'''


@pytest.mark.parametrize("closing_tag", ["</packet>", "", "retry"], ids=["closed", "missing-closing-tag", "relay-retry"])
def test_resident_packet_starts_a_new_path_with_explicit_payload(
    runtime_store: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811 - fixture
    closing_tag: str,
) -> None:
    """Resident 回复的 packet 开启新路径并显式携带业务输入，缺闭合标签时同样生效"""
    del runtime_store
    retry = closing_tag == "retry"
    if retry:
        closing_tag = "</packet>"
        from management_portal.society_service.lineage import program_effect_execution
        from management_portal.society_service.resident.conversation_stream import get_repository
        monkeypatch.setattr(type(get_repository()), "message_business_ref", lambda *args: "family-route/demo")
        original = program_effect_execution._execute_program_effect_component
        attempts = []

        def fail_first_relay(lineage, plan, target, invocation, actor, **kwargs):
            if target == "effect_relay":
                attempts.append(invocation.to_dict())
                if len(attempts) == 1:
                    return {"status": "failed", "error": "database busy", "retryable": True,
                            "typed_outputs": {"commit_state": "not_committed", "retryable": True}}
            return original(lineage, plan, target, invocation, actor, **kwargs)

        monkeypatch.setattr(program_effect_execution, "_execute_program_effect_component", fail_first_relay)
    sent: list[tuple[str, str, str]] = []

    def send(node: dict, prompt: str, _actor: str) -> dict:
        job_id = f"job_{len(sent) + 1}"
        sent.append((str(node["id"]), job_id, prompt))
        return {"message_id": job_id}

    choice = {'key': 'route', 'message': {'text': '负责登录', 'data': {'target': MEMBER, 'confidence': 90, 'prompt': '登录页 500 了'}}}
    monkeypatch.setattr(lineage_test_support, "NODE_MESSAGE_SENDER", send)
    monkeypatch.setattr(
        lineage_test_support, "RESIDENT_MESSAGE_EVIDENCE_RESOLVER",
        lambda _resident_id, job_id, _actor: {
            "job_id": job_id, "reply": "<packet>" + json.dumps(choice, ensure_ascii=False) + closing_tag,
        },
    )
    created = lineage_test_support.create_lineage_with_resident_members({
        "title": "Router chain",
        "nodes": [{"id": ROUTER, "title": "Router"}, {"id": MEMBER, "title": "Member"}],
        "program": {
            "components": [
                {"id": "event_source_inbox", "kind": "event_source", "config": {"event_type": "manual.triggered"}},
                {"id": "effect_ask", "kind": "effect", "config": {"script": ASK, "endpoints": []}},
                {"id": "effect_relay", "kind": "effect", "config": {"script": RELAY, "endpoints": []}},
            ],
            "wires": [
                {'id': 'wire_route', 'kind': 'route', 'source': 'event_source_inbox', 'target': 'effect_ask', 'config': {'invoke_profiles': {'effect': {'arguments': {'router': {'value': ROUTER}}}}}},
                # The Packet's prompt is the Router's reason, not text for the member.
                {'id': 'wire_relay', 'kind': 'route', 'source': ROUTER, 'target': 'effect_relay', 'config': {'invoke_profiles': {'effect': {'arguments': {'prompt': {'value': ''}}}}}},
            ],
        },
    }, ACTOR)
    lineage_id = created["lineage_id"]
    event = lineage_domain.lineage_primitives.make_event(
        "manual.triggered", payload={"prompt": "登录页 500 了"}, correlation="facade-message",
    )

    asked = lineage_domain.dispatch_lineage_program_event(
        lineage_id, "event_source_inbox", event, ACTOR, cursor="manual:facade-message",
    )
    assert asked["results"][0]["status"] == "executed"
    assert sent == [(ROUTER, "job_1", "请选择成员：登录页 500 了")]

    lineage_test_support.record_terminal_execution(ROUTER, "job_1", ACTOR)
    completed = lineage_domain.handle_resident_message_completion(ROUTER, ACTOR, "job_1", lineage_id=lineage_id)

    if retry:
        from datetime import datetime, timedelta, timezone
        from management_portal.society_service.lineage import program_wire_queue
        monkeypatch.setattr(program_wire_queue, "_utc_now", lambda: datetime.now(timezone.utc) + timedelta(hours=1))
        lineage_domain.reconcile_lineage_system_events_as_service(lineage_id)
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        assert [item[0] for item in sent] == [ROUTER, MEMBER]
        return
    # Business context is explicitly carried by the packet.
    assert sent[1][0] == MEMBER and sent[1][2] == "登录页 500 了"
    packet_results = completed["agent_results"][0]["packet_results"]
    relayed = packet_results[0]["deliveries"][0]
    assert relayed["status"] == "executed"
    assert relayed["typed_outputs"]["target"] == MEMBER and relayed["typed_outputs"]["reason"] == "负责登录"


@pytest.mark.parametrize("keys", [("quote", "check", "noise"), ("quote", "noise"), ("noise",)])
@pytest.mark.parametrize("via_loop", [False, True], ids=["direct", "loop"])
def test_resident_output_joins_complete_selector_branches(runtime_store, monkeypatch, keys, via_loop):  # noqa: F811 - fixture
    """直接及重复触发时，仅选择具有匹配输出端口的 Packet。"""
    sent = []

    def send(node, prompt, _actor):
        message_id = f"job_{len(sent) + 1}"
        sent.append((node["id"], message_id, prompt))
        return {"message_id": message_id}

    monkeypatch.setattr(lineage_test_support, "NODE_MESSAGE_SENDER", send)
    monkeypatch.setattr(lineage_test_support, "RESIDENT_MESSAGE_EVIDENCE_RESOLVER", lambda _node, message_id, _actor: {
        "job_id": message_id,
        "reply": "\n".join('<packet>' + json.dumps({"key": key, "message": {"text": key}}) + '</packet>' for key in keys),
    })
    components = [
        {"id": "event_source_start", "kind": "event_source", "config": {"event_type": "manual.triggered"}},
    ]
    wires = [
        {"id": "wire_start", "kind": "route", "source": "event_source_start", "target": ROUTER},
        *({"id": "wire_" + key, "kind": "route", "source": ROUTER, "source_port": "output:" + key,
           "target": MEMBER, "config": {"include_envelope": False}} for key in ("quote", "check")),
    ]
    created = lineage_test_support.create_lineage_with_resident_members({
        "title": "Resident packet outputs", "nodes": [{"id": ROUTER}, {"id": MEMBER}],
        "program": {"components": components, "wires": wires},
    }, ACTOR)
    lineage_id = created["lineage_id"]
    for _ in range(2 if via_loop else 1):
        start = len(sent)
        lineage_domain.emit_program_manual_event(lineage_id, {"event_source_id": "event_source_start", "prompt": "Start"}, ACTOR)
        [(router, mid, _)] = sent[start:]
        assert router == ROUTER
        lineage_test_support.record_terminal_execution(ROUTER, mid, ACTOR)
        lineage_domain.handle_resident_message_completion(ROUTER, ACTOR, mid, lineage_id=lineage_id)
        assert sorted((rid, text) for rid, _, text in sent[start + 1:]) == [
            (MEMBER, key) for key in sorted(keys) if key in ("quote", "check")]
