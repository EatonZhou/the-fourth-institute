"""Generated summary maintenance keeps its Family identity after an external turn.

:module: lineage.family
:design: decision_89b9df038a95, decision_a64b3ea2c3c5
"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from management_portal import permission_system
from management_portal.hatg.contracts import InstructionContext
from management_portal.society_service.family import familize as family_familize
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, intake_domain as resident_intake_domain
from management_portal.society_service.lineage.program_effect_execution import _family_note_context
from management_portal.society_service.resident.intake_domain import deliver_resident_message_content
from tests.support.isa_test_support import run
from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
from tests.support.permission_test_support import Fact, enable
from tests.support.family_tasks_test_support import charters, configured_family, future_creation_store, lineage

EXTERNAL = "resident_ffffffffffff"
FACADE = "resident_111111111111"
MEMBER = "resident_222222222222"
EFFECT = "effect_333333333333"
LINEAGE = "lineage_444444444444"
FAMILY = "fbi_555555555555"
NOTICE = "msg_" + "6" * 32


@pytest.fixture
def maintenance(monkeypatch):
    record = {"resident_id": FACADE, "lineage_id": LINEAGE,
              "family": {"role": "facade", "family_id": FAMILY}}
    monkeypatch.setattr(family_familize, "find_record", lambda rid: record if rid == FACADE else {})
    return SimpleNamespace(
        record=record, context=InstructionContext(caller=EXTERNAL, entry="lineage"),
        args={"resident_id": FACADE},
        view={"function_blocks": [{"id": FAMILY, "elements": [
            {"id": EFFECT, "kind": "component", "key": "summary_check"}],
            "family": {"facade": FACADE, "members": [MEMBER]}}]},
        event=SimpleNamespace(type="resident.work_finished", subject_resident_id=MEMBER, payload={"message_id": NOTICE}),
    )


def bind(m, **overrides):
    values = dict(lineage=m.view, effect_id=EFFECT, instruction="GetFacadeSummaryStatus",
                  arguments=m.args, context=m.context, lineage_id=LINEAGE, event=m.event)
    values.update(overrides)
    return _family_note_context(**values)


@pytest.mark.parametrize("key", ["summary_check", "summary_rollup", "memory_rollup"])
def test_only_generated_summary_maintenance_uses_own_facade(maintenance, key):
    m = maintenance
    m.view["function_blocks"][0]["elements"][0]["key"] = key
    if key != "summary_check":
        m.event.type = "time.reached"
    assert bind(m).caller == FACADE
    assert m.context.caller == EXTERNAL
    assert bind(m, instruction="UpdateResident").caller == EXTERNAL


@pytest.mark.parametrize("change", [
    "workflow", "router", "other-effect", "other-family", "other-lineage", "other-target",
    "other-trigger", "facts", "source-message", "missing-id", "invalid-id", "no-event",
    "arrival", "other-member", "role-subject", "timer-on-check", "completion-on-rollup",
    "web", "deleted", "not-facade", "moved-facade", "relay",
])
def test_summary_capability_does_not_bypass_other_authorization(maintenance, change):
    m = maintenance
    block = m.view["function_blocks"][0]
    overrides = {}
    if change in {"workflow", "router"}:
        block["elements"][0]["key"] = "workflow:summary_check" if change == "workflow" else "router"
    elif change == "other-effect":
        overrides["effect_id"] = "effect_999999999999"
    elif change == "other-family":
        block["id"] = "fbi_999999999999"
    elif change == "other-lineage":
        overrides["lineage_id"] = "lineage_999999999999"
    elif change == "other-target":
        m.args["resident_id"] = MEMBER
    elif change == "other-trigger":
        m.args["trigger"] = "recovery"
    elif change in {"facts", "source-message"}:
        m.args["facts" if change == "facts" else "source_message_id"] = {"text": "untrusted"}
    elif change == "missing-id":
        del m.event.payload["message_id"]
    elif change == "invalid-id":
        m.args["resident_id"] = "arbitrary"
    elif change == "no-event":
        overrides["event"] = None
    elif change == "arrival":
        m.event.type = "resident.message_received"
    elif change in {"other-member", "role-subject"}:
        m.event.subject_resident_id = EXTERNAL if change == "other-member" else FACADE
    elif change == "timer-on-check":
        m.event.type = "time.reached"
    elif change == "completion-on-rollup":
        block["elements"][0]["key"] = "summary_rollup"
    elif change == "web":
        overrides["context"] = InstructionContext(caller=EXTERNAL, entry="web")
    elif change == "deleted":
        m.record.clear()  # The facade has been physically retired.
    elif change == "not-facade":
        m.record["family"]["role"] = "member"
    elif change == "moved-facade":
        m.record["lineage_id"] = "lineage_999999999999"
    elif change == "relay":
        overrides["instruction"] = "RelayRequest"
    if change in {'other-trigger', 'facts', 'source-message'}:
        from management_portal.hatg.catalog import declaration
        from management_portal.hatg.contracts import InstructionError
        with pytest.raises(InstructionError, match='不接受参数'):
            declaration('GetFacadeSummaryStatus').validate_arguments(m.args)
        return
    assert bind(m, **overrides).caller == EXTERNAL


@pytest.fixture
def authorized_family(configured_family, monkeypatch):
    # Enable real PAR only after the isolated Family has been created.
    p = enable(monkeypatch)
    body, block = configured_family
    facade = block["family"]["facade"]
    p.place(Fact("resident", facade))
    p.deny(EXTERNAL, facade, "@contributor")
    p.grant(facade, facade, "@contributor")
    p.place(Fact('resident', block['family']['steward']))
    p.grant(facade, block['family']['steward'], '@message')
    p.deny(EXTERNAL, block['family']['steward'], '@message')
    from management_portal.society_service.resident import protocol as resident_protocol
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_RESIDENT_INPUT)
    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", deliver_resident_message_content)
    yield body, block
    permission_system.forget_implementation()


@pytest.mark.parametrize("replay_receipt", ["accepted", "unsubmitted"])
def test_native_summary_delivery_preserves_facade_authority_and_idempotence(authorized_family, monkeypatch, replay_receipt):
    from management_portal.hatg import isa_client
    from management_portal.society_service.family import maintenance
    from management_portal.society_service.resident_context import work_summary

    _, block = authorized_family
    family = block["family"]
    facade, steward = family["facade"], family["steward"]
    member = family["members"][0]
    notification = {"message_id": NOTICE, "content_parts": [{"type": "text", "text": "固定本轮摘要材料"}]}
    args = {"resident_id": steward, "business_ref": "duty/family-work-summary", "message": notification}
    assert run("DeliverMessage", args, actor=EXTERNAL, entry="lineage").error["code"] == "instruction.forbidden"
    receipt = "unsubmitted"
    calls = []

    def summary_view(actor, resident):
        assert (actor, resident) == (facade, member)
        return {"missing_message_ids": []}

    def summary_inputs(actor, resident, *, overview_only):
        assert (actor, resident, overview_only) == (facade, facade, True)
        return {"needs_update": True, "notification_delivery": {"status": receipt}, "notification": notification}

    def dispatch(actor, name, arguments, *, key):
        assert (actor, name, key) == (facade, "DeliverMessage", NOTICE)
        calls.append(key)
        return run(name, arguments, actor=actor, entry="lineage", key=key).raise_for_error()

    monkeypatch.setattr(work_summary, "maintenance_view", summary_view)
    monkeypatch.setattr(work_summary, "get_facade_summary_inputs", summary_inputs)
    monkeypatch.setattr(isa_client, "call", dispatch)
    idle = {"work_state": "idle", "queued_count": 0}
    assert maintenance.summarize(family, member, NOTICE, idle) == "closed"
    repo = resident_conversation_stream.get_repository()
    message = deepcopy(repo.message(steward, NOTICE))
    assert message["author_id"] == facade
    receipt = replay_receipt
    assert maintenance.summarize(family, member, NOTICE, idle) == "closed"
    assert calls == [NOTICE] * (2 if receipt == "unsubmitted" else 1)
    assert repo.message(steward, NOTICE) == message
    assert len(repo.state_store.mailbox_entries([steward], message_ids=[NOTICE])) == 1
    repo.commit_user_message(steward, repo.message(steward, NOTICE))
    repo.set_input_state(steward, NOTICE, "cancelled")
    assert maintenance.summarize(family, member, NOTICE, idle) == "closed"
    assert repo.input_state(steward, NOTICE)["state"] == "cancelled"
    assert run("DeliverMessage", args, actor=EXTERNAL, entry="lineage").error["code"] == "instruction.forbidden"
