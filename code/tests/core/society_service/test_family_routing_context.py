"""Compact Router tasks and permission-checked, on-demand routing material.

:module: lineage.team
:design: decision_89b9df038a95
"""
import json

import pytest

from management_portal.society_service.family import tasks as family_tasks, routing_context as family_routing_context
from management_portal.society_service.family import chat_preferences as family_chat_preferences, chat_storage as family_chat_storage; from management_portal.society_service.resident import access as resident_access
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, input_queue_domain as resident_input_queue_domain
from management_portal.society_service.resident.record_domain import find_resident
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
from tests.support.isa_test_support import ACTOR, ok
from tests.support.family_tasks_test_support import charters, configured_family, future_creation_store, lineage  # noqa: F401


def request(family):
    mid = "msg_10000000000000000000000000000001"
    message = resident_input_queue_domain.build_message("user", "请查看 ${facts}", ACTOR, message_id=mid)
    resident_conversation_stream.get_repository().accept_user_message(family["facade"], message)
    return {"resident_id": family["facade"], "message_id": mid}


def test_route_size_independent_of_roster_and_previous_text(configured_family):
    _, block = configured_family
    family = block["family"]
    router = find_resident(family["router"])
    facts = {"message_id": "original", "facade": family["facade"], "sender": ACTOR,
             "content": [{"type": "text", "text": "hello"}]}
    lean = family_tasks.render(router, "route", facts)
    full = {**facts, "routing": {"members": ["resident_abcd" + str(i) for i in range(500)],
             "candidates": [{"current_focus": "大段无关工作" * 5000}]},
            "previous_round": {"request": "旧请求" * 6000, "reply": "旧答复" * 16000}}
    assert family_tasks.render(router, "route", full) == lean
    assert len(lean) < 700


def test_dispatch_does_not_prefetch_summaries_and_keeps_retry_text(configured_family, monkeypatch):
    from management_portal.society_service.resident_context.store import ResidentContextStore
    from management_portal.society_service.family import definition as family_definition; from management_portal.society_service.resident import intake_domain as resident_intake_domain, protocol as resident_protocol
    from tests.support.family_tasks_test_support import deliver_resident_message_content
    from tests.support.family_tasks_test_support import _evaluate_task_effect
    monkeypatch.setattr(ResidentContextStore, "documents", lambda *a: pytest.fail("automatic summary prefetch"))
    body, block = configured_family
    family = block["family"]
    source = request(family)
    repository = resident_conversation_stream.get_repository()
    repository.set_input_state(family['facade'], source['message_id'], 'queued')
    repository.commit_user_message(family['facade'], repository.stored_message(family['facade'], source['message_id']))
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_RESIDENT_INPUT)
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', deliver_resident_message_content)
    from management_portal.society_service.family.arrival_authority import bind_router_request
    effect_id = next(e["id"] for e in family_definition.family_elements(body, block) if e.get("key") == "router")
    event = {"id": "event_2000000000000001", "type": "resident.message_received",
             "subject_resident_id": family["facade"], "payload": {**source, "relay_depth": 0, "author_id": ACTOR}}

    def bind(router):
        inputs = {"event": event, "arguments": {"router": router}}
        bind_router_request(body, effect_id, family_definition.FAMILY_ROUTER_SCRIPT, inputs, ACTOR)
        assert "content_parts" not in event["payload"]
        return inputs["arguments"]

    with pytest.raises(PermissionError):
        bind(family["steward"])

    def dispatch():
        return _evaluate_task_effect(family_definition.FAMILY_ROUTER_SCRIPT, bind(family["router"]), event,
            deliver_message=lambda args: ok('DeliverMessage', args, actor=family['facade']))
    sent = dispatch()
    repo = resident_conversation_stream.get_repository()
    accepted = repo.stored_message(family['router'], sent['request_message_id'])
    original = accepted['content_parts'][0]['text']
    assert "routing" not in original and "previous_round" not in original
    assert all(rid not in original for rid in [*family["members"], family["steward"]])
    monkeypatch.setattr(family_tasks, "render", lambda *a, **k: pytest.fail("replay rerendered"))
    assert dispatch() == sent
    assert repo.stored_message(family['router'], sent['request_message_id']) == accepted
    repository.set_input_state(family['facade'], source['message_id'], 'cancelled')
    assert dispatch() == {"state": "withdrawn"}


def test_request_reader_skips_candidate_discovery(configured_family, monkeypatch):
    _, block = configured_family
    family = block["family"]
    args = request(family)
    repository = resident_conversation_stream.get_repository()
    repository.set_input_state(family["facade"], args["message_id"], "queued")
    monkeypatch.setattr(family_chat_preferences, "allowed", lambda *a: pytest.fail("roster prefetch"))
    result = ok("GetRelayContext", {**args, "section": "request"}, actor=family["facade"])
    assert result["request"]["input_state"]["state"] == "queued"
    assert result["request"]["author_id"] == ACTOR
    assert "members" not in result and "chat_preferences" not in result


def test_member_reader_honors_scope_and_is_read_only(configured_family):
    body, block = configured_family
    family = block["family"]
    args = request(family)
    a, b = family["members"]
    family_chat_preferences.change(family["facade"], ACTOR, b, "mute", True)
    result = ok("GetRelayContext", args, actor=family["router"])
    assert {m["resident_id"] for m in result["members"]} == {a, b, family["steward"]}
    assert "previous_round" not in result and "summary" not in str(result)
    result = ok("GetRelayContext", {**args, "section": "previous_round"})
    assert result["previous_round"] is None
    state = get_lineage_data_store().family_relays.get(body["lineage_id"], family["facade"])
    assert args["message_id"] not in state.get("continuations", {})
    with get_lineage_data_store().database.read() as connection:
        assert family_chat_storage.read_snapshot(connection, family["facade"], args["message_id"]) == {"muted_member_ids": [], "solo_member_id": ""}

    # After admission the reader observes the request's frozen sender policy.
    get_lineage_data_store().database.write(lambda connection: family_chat_storage.capture(
        connection, family["facade"], ACTOR, args["message_id"]))
    family_chat_preferences.change(family["facade"], ACTOR, b, "mute", False)
    frozen = ok("GetRelayContext", args, actor=family["router"])
    assert [m["resident_id"] for m in frozen["members"]] == [a, family["steward"]]


def test_previous_reader_returns_frozen_round_without_scanning_history(configured_family, monkeypatch):
    body, block = configured_family
    family = block["family"]
    args = request(family)
    prior = {"message_id": "old", "request": {"text": "唯一旧问题"}, "reply": {"text": "唯一旧答案"}}
    with get_lineage_data_store().family_relays.transaction(body["lineage_id"], family["facade"]) as ledger:
        ledger.setdefault("continuations", {})[args["message_id"]] = {"previous_round": prior}
    repository = resident_conversation_stream.get_repository()
    monkeypatch.setattr(repository, "snapshot", lambda *a, **k: pytest.fail("reader rescanned history"))
    assert ok("GetRelayContext", {**args, "section": "previous_round"})["previous_round"] == prior
    monkeypatch.setattr(resident_access, "visible_resident_records", lambda *a: [])
    with pytest.raises(PermissionError):
        family_routing_context.read(family["facade"], args["message_id"], "unauthorized", section="previous_round")


def test_read_permission_is_enforced_before_accessing_messages(configured_family, monkeypatch):
    from tests.support.permission_test_support import enable, Fact
    from tests.support.isa_test_support import run
    body, block = configured_family
    family = block["family"]
    args = request(family)
    permissions = enable(monkeypatch)
    permissions.place(Fact('lineage', body['lineage_id']), Fact('resident', family['facade']))
    permissions.grant(family['router'], body['lineage_id'], '@viewer')
    permissions.grant(family['router'], family['facade'], '@viewer')
    assert ok('GetRelayContext', args, actor=family['router'])['members']
    permissions.deny(family['router'], family['facade'], '@viewer')
    monkeypatch.setattr(resident_conversation_stream.get_repository(), 'message',
                        lambda *a: pytest.fail('unauthorized message read'))
    assert run('GetRelayContext', args, actor=family['router']).status != 'committed'
