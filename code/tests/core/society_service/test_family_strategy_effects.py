"""Family template strategies composed of public Effect calls.

:module: platform.core
"""

from management_portal.society_service.family import definition as family_definition, maintenance
from management_portal.society_service.resident_context import work_summary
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


def run(script, results, *, event=None, packet=None, arguments=ARGUMENTS):
    calls = []

    def execute(request):
        calls.append((request.instruction, request.arguments))
        return CallResult(True, results[request.instruction])

    inputs = {"arguments": arguments, "event": event or {}, "packet": packet or {}}
    result = Interpreter(parse(script), inputs, execute).run()
    assert result.status == "succeeded", result.error
    return result.outputs, calls


def test_missing_completed_round_attaches_the_same_reminder_on_replay(monkeypatch):
    reminder = {"message_id": REMINDER, "content_parts": [{"type": "text", "text": "摘要提醒"}]}
    family = {"facade": FACADE, "steward": STEWARD}
    def view(facade, member):
        assert (facade, member) == (FACADE, MEMBER)
        return {"missing_message_ids": [COMPLETED], "reminder": reminder}

    monkeypatch.setattr(work_summary, "maintenance_view", view)
    deliveries = []
    monkeypatch.setattr(maintenance, "deliver_resident_message", lambda **args: deliveries.append(args))
    for _ in range(2):
        assert maintenance.summarize(family, MEMBER, COMPLETED, {"work_state": "running"}) == "waiting"
    assert deliveries == [dict(actor=FACADE, identity={"resident_id": MEMBER}, message=reminder,
                               business_ref="duty/work-summary-reminder", activation_policy="attach_to_next",
                               idempotency_key=REMINDER)] * 2


def test_rollup_delivers_the_read_owners_message_without_rendering_a_second_one(monkeypatch):
    notification = {"message_id": ROLLUP, "content_parts": [{"type": "text", "text": "本次摘要材料"}]}
    def overview(facade, actor, *, overview_only):
        assert (facade, actor, overview_only) == (FACADE, FACADE, True)
        return {"needs_update": True, "notification": notification, "notification_delivery": {"status": "unsubmitted"}}

    monkeypatch.setattr(work_summary, "get_facade_summary_inputs", overview)
    monkeypatch.setattr(work_summary, "maintenance_view", lambda *args: {})
    deliveries = []
    monkeypatch.setattr(maintenance, "deliver_resident_message", lambda **args: deliveries.append(args))
    assert maintenance.summarize({"facade": FACADE, "steward": STEWARD}, MEMBER, COMPLETED,
                                 {"work_state": "idle", "queued_count": 0}) == "closed"
    assert deliveries == [dict(actor=FACADE, identity={"resident_id": STEWARD}, message=notification,
                              business_ref="duty/family-work-summary", activation_policy="enqueue_and_trigger",
                              idempotency_key=ROLLUP)]


def test_rollup_stops_for_busy_steward(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(work_summary, "maintenance_view", lambda *args: {})
    overview, delivery = Mock(), Mock()
    monkeypatch.setattr(work_summary, "get_facade_summary_inputs", overview)
    monkeypatch.setattr(maintenance, "send", delivery)
    assert maintenance.summarize({"facade": FACADE, "steward": STEWARD}, MEMBER, COMPLETED,
                                 {"work_state": "running", "queued_count": 0}) == "waiting"
    overview.assert_not_called()
    delivery.assert_not_called()


def test_router_delivers_once_per_event_with_original_reference_and_request():
    event = {"id": "event_1234567890abcdef", "payload": {
        "resident_id": FACADE, "message_id": COMPLETED, "relay_depth": 0,
    }}
    result = {"request": {"author_id": "operator", "content_parts": [
        {"type": "text", "text": "保留原请求"},
        {"type": "resource", "address": "article_aaaaaaaaaaaa"},
    ]}}
    arguments = {**ARGUMENTS, "arrival_request": result["request"]}
    results = {"DeliverMessage": {"message_id": ROLLUP}}
    script = family_definition.FAMILY_ROUTER_SCRIPT
    output, calls = run(script, results, event=event, arguments=arguments)
    (instruction, delivery), = calls
    assert instruction == "DeliverMessage"
    assert delivery["resident_id"] == ROUTER
    assert delivery["business_ref"] == f"family-route/{FACADE}/message/{COMPLETED}"
    assert delivery["message"]["message_id"] == "msg_d0660000000000011234567890abcdef"
    brief = delivery["message"]["content_parts"][0]["text"]
    assert "article_aaaaaaaaaaaa" in brief and "operator" in brief and "保留原请求" in brief
    assert output["request_message_id"] == ROLLUP
    assert run(script, results, event=event, arguments=arguments)[1] == calls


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
    from management_common.tasks import runtime as business_tasks_runtime
    def start_scanner(owner, *, leadership_changed):
        assert leadership_changed == service.coordinator.notify_scanner_election
        calls.append(owner)
    monkeypatch.setattr(business_tasks_runtime, "service_lifespan", start_scanner)
    service = object.__new__(server.SocietyServiceServer)
    service.projections_enabled = True
    from management_portal.society_service.lineage import effect_script_journal
    monkeypatch.setattr(effect_script_journal, "recover_orphaned_activations", lambda: calls.append("recover"))
    for name in ("instruction_maintenance", "resident_conversation_event_relay", "coordinator"):
        setattr(service, name, SimpleNamespace(start=lambda name=name: calls.append(name)))
    service.coordinator.notify_scanner_election = lambda *_: None
    for _ in range(3):
        service.serve_forever()
    assert calls.count("restore") == 3
    assert calls.count("SocietyService") == 3
    assert calls.index("restore") < calls.index("SocietyService") < calls.index("coordinator")
    assert calls.index("resident_conversation_event_relay") < calls.index("recover") < calls.index("coordinator") < calls.index("serve")
