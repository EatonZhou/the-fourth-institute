"""Family template strategies composed of public Effect calls.

:module: platform.core
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from management_portal.society_service.family import definition as family_definition, tasks as family_tasks
from management_portal.society_service.lineage.effect_script import CallResult, Interpreter, parse


MEMBER = "resident_aaaaaaaaaaaa"
FACADE = "resident_bbbbbbbbbbbb"
STEWARD = "resident_cccccccccccc"
COMPLETED = "msg_" + "1" * 32
ROLLUP = "msg_" + "2" * 32
REMINDER = "msg_" + "3" * 32
ROUTER = "resident_dddddddddddd"
ARGUMENTS = {"facade": FACADE, "steward": STEWARD, "router": ROUTER,
             "members": [MEMBER], "threshold": 60}


def run(script, results, *, event=None, packet=None):
    calls = []

    def execute(request):
        calls.append((request.instruction, request.arguments))
        return CallResult(True, results[request.instruction])

    inputs = {"arguments": ARGUMENTS, "event": event or {}, "packet": packet or {}}
    result = Interpreter(parse(script), inputs, execute).run()
    assert result.status == "succeeded", result.error
    return result.outputs, calls


def test_missing_completed_round_attaches_the_same_reminder_on_replay():
    event = {"subject_resident_id": MEMBER, "payload": {"message_id": COMPLETED}}
    notification = {"message_id": REMINDER, "content_parts": [{"type": "text", "text": "摘要提醒"}]}
    results = {
        "GetResidentSummaries": {"summaries": [{"resident_id": MEMBER, "missing_message_ids": [COMPLETED],
                                               "reminder": notification}]},
        "DeliverMessage": {"message_id": REMINDER},
    }
    script = family_definition.FAMILY_SUMMARY_CHECK_SCRIPT
    outcome, calls = run(script, results, event=event)
    assert calls[0] == ("GetResidentSummaries", {"resident_ids": [MEMBER], "include_maintenance": True})
    name, delivery = calls[1]
    assert name == "DeliverMessage"
    assert delivery["resident_id"] == MEMBER
    assert delivery["activation_policy"] == "attach_to_next"
    assert delivery["business_ref"] == "duty/work-summary-reminder"
    assert delivery["message"] == notification
    assert outcome == {"status": "reminder_attached", "message_id": REMINDER}
    assert run(script, results, event=event)[1] == calls


def test_rollup_delivers_the_read_owners_message_without_rendering_a_second_one():
    notification = {"message_id": ROLLUP, "content_parts": [{"type": "text", "text": "本次摘要材料"}]}
    results = {
        "ListResidentStates": {"states": [{"state": {"work_state": "idle", "queued_count": 0}}]},
        "GetFacadeSummaryStatus": {"needs_update": True, "notification": notification},
        "DeliverMessage": {"message_id": ROLLUP},
    }
    outcome, calls = run(family_definition.FAMILY_SUMMARY_ROLLUP_SCRIPT, results)
    assert calls[-1] == ("DeliverMessage", {"resident_id": STEWARD, "message": notification,
                                          "business_ref": "duty/family-work-summary"})
    assert outcome == {"status": "requested", "message_id": ROLLUP}


def test_rollup_stops_for_busy_steward():
    results = {"ListResidentStates": {"states": [{"state": {"work_state": "running", "queued_count": 0}}]}}
    outcome, calls = run(family_definition.FAMILY_SUMMARY_ROLLUP_SCRIPT, results)
    assert outcome == {"status": "busy"}
    assert len(calls) == 1


def test_router_delivers_once_per_event_with_original_reference_and_request():
    event = {"id": "event_1234567890abcdef", "payload": {
        "resident_id": FACADE, "message_id": COMPLETED, "relay_depth": 0,
    }}
    result = {"request": {"author_id": "operator", "content_parts": [
        {"type": "text", "text": "保留原请求"},
        {"type": "resource", "address": "article_aaaaaaaaaaaa"},
    ]}}
    results = {"GetRelayContext": result, "DeliverMessage": {"message_id": ROLLUP}}
    script = family_definition.FAMILY_ROUTER_SCRIPT
    output, calls = run(script, results, event=event)
    assert calls[0] == ("GetRelayContext", {"resident_id": FACADE, "message_id": COMPLETED, "section": "request"})
    assert calls[1][0] == "DeliverMessage"
    assert calls[1][1]["resident_id"] == ROUTER
    assert calls[1][1]["business_ref"] == f"family-route/{FACADE}/message/{COMPLETED}"
    assert calls[1][1]["message"]["message_id"] == "msg_d0660000000000011234567890abcdef"
    assert "article_aaaaaaaaaaaa" in calls[1][1]["message"]["content_parts"][0]["text"]
    assert output["request_message_id"] == ROLLUP
    assert run(script, results, event=event)[1] == calls


def test_open_target_continues_relay_and_closed_target_triggers_arrangement():
    event = {"id": "event_1234567890abcdef",
             "payload": {"input_business_ref": f"family-route/{FACADE}/message/{COMPLETED}"}}
    packet = {"message": {"data": {"target": MEMBER, "confidence": 90, "scope": "in",
                                    "continue_previous": True}}}
    script = family_definition.FAMILY_ROUTE_RELAY_SCRIPT
    for status, wanted in (("ready", "RelayRequest"), ("unavailable", "DeliverMessage")):
        results = {"CheckRelayTarget": {"status": status, "remaining_percent": 3},
                   "RelayRequest": {"status": "relayed"}, "DeliverMessage": {"message_id": ROLLUP}}
        output, calls = run(script, results, event=event, packet=packet)
        assert calls[0] == ("CheckRelayTarget", {"resident_id": FACADE, "member_id": MEMBER})
        assert [name for name, _ in calls] == ["CheckRelayTarget", wanted]
        if status == "ready":
            assert output["target"] == MEMBER
            assert calls[1][1]["continue_previous"] is True
        else:
            assert output["state"] == "waiting_for_steward"
            assert calls[1][1]["resident_id"] == STEWARD


def test_normal_startup_never_runs_explicit_migration(monkeypatch):
    from types import SimpleNamespace
    from management_portal.society_service import server, system_workflow_switches

    calls = []

    monkeypatch.setattr(system_workflow_switches, "restore", lambda: calls.append("restore"))
    monkeypatch.setattr(server.DrainingStreamServer, "serve_forever", lambda *_: calls.append("serve"))
    monkeypatch.setattr(server, "_start_resident_context_worker", lambda: None)
    from management_portal.society_service.script_runs import worker as script_worker
    monkeypatch.setattr(script_worker, "start_worker", lambda: None)
    monkeypatch.setattr(server.threading.Thread, "start", lambda _: None)
    service = object.__new__(server.SocietyServiceServer)
    service.projections_enabled = True
    for name in ("instruction_maintenance", "resident_conversation_event_relay",
                 "resident_resource_projection", "family_resource_projection",
                 "effect_recovery_worker", "coordinator"):
        setattr(service, name, SimpleNamespace(start=lambda name=name: calls.append(name)))
    for _ in range(3):
        service.serve_forever()
    assert calls.count("restore") == 3
    assert calls.index("effect_recovery_worker") < calls.index("coordinator") < calls.index("serve")
