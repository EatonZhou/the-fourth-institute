"""Quoted replies use one verified Family delivery capability, not Project membership.

:module: lineage.family
:design: decision_9ad68dd077d4, decision_89b9df038a95
"""
from management_portal.society_service import relay_domain
from types import SimpleNamespace

import pytest

from management_common.principal.principal_core import message_origin
from management_portal.hatg.contracts import InstructionContext
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
from management_portal.society_service.resident.input_queue_domain import build_message as _message
from management_portal.society_service.resident.record_domain import find_resident as _find_resident
from management_portal.society_service.lineage.program_effect_execution import _family_note_context
from tests.support.isa_test_support import run
from tests.support.permission_test_support import Fact, permissions  # noqa: F401
from tests.support.family_continued_relay_test_support import relay_family, team, owners  # noqa: F401

EXTERNAL = "storage-outsider"
EFFECT = "effect_123456789abc"


@pytest.fixture
def reply(relay_family, permissions):
    f = relay_family
    permissions.place(Fact("resident", f.facade), Fact("resident", f.member))
    permissions.deny(EXTERNAL, f.facade, "@contributor")
    permissions.grant(f.facade, f.facade, "@contributor")
    f.accounts[0]["quota_reserve"]["windows"][0]["remaining_percent"] = 80
    repo = resident_conversation_stream.get_repository()
    outbound = _message("agent", "Who owns this change?", f.facade)
    outbound.update(recipients=[{"kind": "user", "id": EXTERNAL}],
                    origin=message_origin(f.facade, initiated_by=f.member))
    repo.append_message(f.facade, outbound)
    original = _message("user", "I did not write it; the actual owner is still unknown.", EXTERNAL)
    original["quote"] = {"message_id": outbound["message_id"], "author_id": f.facade, "text": "Who owns this change?"}
    repo.append_message(f.facade, original)
    repo.set_input_state(f.facade, original["message_id"], "queued")
    original = repo.message(f.facade, original["message_id"])
    record = _find_resident(f.facade)
    view = {"function_blocks": [{"id": record["family"]["family_id"],
             "elements": [{"id": EFFECT, "kind": "component", "key": "router"}],
             "family": {"facade": f.facade, "members": [f.member], "steward": f.steward}}]}
    args = dict(resident_id=f.facade, message_id=original["message_id"], member_id=f.member)
    event = SimpleNamespace(type="resident.message_received", subject_resident_id=f.facade,
                            payload={**args, "direct_member_id": f.member})
    return SimpleNamespace(f=f, repo=repo, original=original, view=view, args=args, event=event,
                           lineage=record["lineage_id"], context=InstructionContext(caller=EXTERNAL, entry="lineage"))


def context(r, **overrides):
    return _family_note_context(overrides.get("view", r.view), overrides.get("effect", EFFECT),
           overrides.get("instruction", "RelayRequest"), overrides.get("args", r.args),
           overrides.get("context", r.context), lineage_id=overrides.get("lineage", r.lineage),
           event=overrides.get("event", r.event))


def test_external_reply_isa_denial_then_scoped_original_delivery_once(reply):
    r = reply
    denied = run("RelayRequest", r.args, actor=EXTERNAL, entry="lineage")
    assert denied.error["code"] == "instruction.forbidden"
    c = context(r)
    assert c.caller == r.f.facade
    delivered = run("RelayRequest", r.args, actor=c.caller, entry=c.entry).raise_for_error()
    assert delivered["status"] == "relayed"
    message = r.repo.message(r.f.member, delivered["message_id"])
    assert message["author_id"] == EXTERNAL
    assert message["content_parts"] == r.original["content_parts"]
    assert r.repo.message(r.f.facade, r.original["message_id"]) == r.original
    assert run("RelayRequest", r.args, actor=c.caller, entry=c.entry).raise_for_error() == delivered
    # The sender never gained contributor, including after a successful automatic relay.
    assert run("RelayRequest", r.args, actor=EXTERNAL).error["code"] == "instruction.forbidden"


@pytest.mark.parametrize("change", ["ordinary", "other-effect", "other-family", "other-lineage", "web",
                                  "other-subject", "other-message", "forged-member", "no-quote",
                                  "other-author", "review", "reassign", "other-instruction", "wrong-event"])
def test_automatic_capability_is_bound_to_generated_router_arrival_and_saved_quote(reply, change):
    r = reply
    kwargs = {}
    if change == "ordinary":
        r.view["function_blocks"][0]["elements"][0]["key"] = "workflow:" + EFFECT
    elif change == "other-effect":
        kwargs["effect"] = "effect_ffffffffffff"
    elif change == "other-family":
        r.view["function_blocks"][0]["id"] = "fbi_ffffffffffff"
    elif change == "other-lineage":
        kwargs["lineage"] = "lineage_ffffffffffff"
    elif change == "web":
        kwargs["context"] = InstructionContext(caller=EXTERNAL, entry="web")
    elif change == "other-subject":
        r.event.subject_resident_id = r.f.spare
    elif change == "other-message":
        kwargs["args"] = {**r.args, "message_id": r.f.message}
    elif change == "forged-member":
        r.args["member_id"] = r.event.payload["direct_member_id"] = r.f.spare
    elif change == "no-quote":
        r.args["message_id"] = r.event.payload["message_id"] = r.f.message
    elif change == "other-author":
        kwargs["context"] = InstructionContext(caller="another-sender", entry="lineage")
    elif change in {"review", "reassign"}:
        kwargs["args"] = {**r.args, ("quota_reviewed" if change == "review" else "reassign"): True}
    elif change == "other-instruction":
        kwargs["instruction"] = "UpdateResident"
    elif change == "wrong-event":
        r.event.type = "manual.triggered"
    assert context(r, **kwargs).caller != r.f.facade


@pytest.mark.parametrize("state", ["cancelled", "failed"])
def test_scoped_relay_keeps_original_stop_and_failure_boundary(reply, state):
    r = reply
    r.repo.set_input_state(r.f.facade, r.original["message_id"], state)
    c = context(r)
    result = run("RelayRequest", r.args, actor=c.caller, entry=c.entry)
    if state == "cancelled":
        assert result.raise_for_error()["status"] == "withdrawn"
    else:
        assert result.error
    assert r.original["message_id"] not in family_facade.relay_links(
        _find_resident(r.f.facade))


def test_finished_effect_retains_actual_caller_after_instruction_receipt_cleanup():
    from management_portal.society_service.lineage.effect_script_journal import call_summary
    calls = call_summary({"calls": {"c1": {"caller": "resident_123456789abc", "instruction": "RelayRequest",
                         "instruction_id": "inst_lin_example", "ok": True}}})
    assert calls[0]["caller"] == "resident_123456789abc"


@pytest.mark.parametrize("mutation", ["none", "cancelled", "other-message", "other-trigger", "extra-facts", "other-facade", "ordinary", "other-author"])
def test_external_unquoted_arrival_can_only_ask_its_own_router_to_choose(reply, mutation):
    r = reply
    message = _message("user", "An ordinary request without a quote.", EXTERNAL)
    r.repo.append_message(r.f.facade, message)
    r.repo.set_input_state(r.f.facade, message["message_id"], "queued")
    r.event.payload.update(message_id=message["message_id"], direct_member_id="")
    args = dict(resident_id=r.f.facade, message_id=message["message_id"], section="request")
    kwargs = {}
    if mutation == "cancelled":
        r.repo.set_input_state(r.f.facade, message["message_id"], "cancelled")
    elif mutation == "other-message":
        args["message_id"] = r.f.message
    elif mutation == "other-trigger":
        r.event.type = "manual.triggered"
    elif mutation == "extra-facts":
        args["facts"] = {"content": "forged"}
    elif mutation == "other-facade":
        args["resident_id"] = r.f.spare
    elif mutation == "ordinary":
        r.view["function_blocks"][0]["elements"][0]["key"] = "workflow:" + EFFECT
    elif mutation == "other-author":
        kwargs["context"] = InstructionContext(caller="another-sender", entry="lineage")
    c = context(r, instruction="GetRelayContext", args=args, **kwargs)
    if mutation == "extra-facts":
        result = run("GetRelayContext", args, actor=c.caller, entry=c.entry)
        assert result.error["code"] == "instruction.invalid_arguments"
        return
    assert (c.caller == r.f.facade) == (mutation in {"none", "cancelled"})
    if c.caller == r.f.facade:
        read = run("GetRelayContext", args, actor=c.caller, entry=c.entry).raise_for_error()
        assert read["request"]["input_state"]["state"] == ("cancelled" if mutation == "cancelled" else "queued")
        assert message["message_id"] not in family_facade.relay_links(_find_resident(r.f.facade))


def test_nested_facade_retries_transfer_without_account_service(relay_family, monkeypatch):
    from tests.support.cross_owner_storage_test_support import ACTOR
    from management_portal.society_service.family import role_intake as family_quota

    f = relay_family
    repo = resident_conversation_stream.get_repository()
    from management_portal.society_service.state_store import get_lineage_data_store
    f.nest()
    def unexpected_account_query():
        pytest.fail("relay consulted the account service")
    monkeypatch.setattr(family_quota.execution_port, "service", unexpected_account_query)
    result = relay_domain.relay_message(f.facade, f.message, f.member, ACTOR)
    assert result["status"] == "relayed"
    assert result["member_id"] == f.member
    original = repo.message(f.facade, f.message)
    delivered = repo.message(f.member, result["message_id"])
    assert delivered["content_parts"] == original["content_parts"]
    assert delivered["author_id"] == original["author_id"]
    assert relay_domain.relay_message(f.facade, f.message, f.member, ACTOR) == result


def test_stewards_new_assignment_keeps_its_author_across_a_correlated_facade(relay_family):
    from tests.support.cross_owner_storage_test_support import ACTOR
    from management_portal.society_service.resident import protocol

    f = relay_family
    f.nest()
    repo = resident_conversation_stream.get_repository()
    outer = relay_domain.relay_message(f.facade, f.message, f.steward, ACTOR)
    request = _message("user", "Compile the separate materials branch", f.steward)
    request["business_ref"] = family_facade.relay_mark(f.facade, f.message)
    receipt = run("DeliverMessage", {
        "resident_id": f.member, "business_ref": request["business_ref"],
        "message": {"message_id": request["message_id"], "content_parts": request["content_parts"]},
    }, actor=f.steward).raise_for_error()
    mid = receipt["message_id"]
    assert repo.message(f.member, mid)["author_id"] == f.steward
    repo.set_input_state(f.member, mid, "failed", error={"message": "previous routing failure"})
    repo.reopen_input(f.member, mid, routing_retry=True)
    assert family_facade.relay_sender((f.member, mid), request) == f.steward
    target = relay_domain.relay_message(f.member, mid, f.spare, ACTOR)
    assert target["status"] == "relayed"
    assert relay_domain.relay_message(f.member, mid, f.spare, ACTOR) == target
    copy = repo.message(f.spare, target["message_id"])
    assert copy["content_parts"] == request["content_parts"]
    round_ = protocol.recent_rounds(f.member, ACTOR)["rounds"][-1]
    assert round_["message_id"] == mid
    assert round_["routing_retry_at"] == repo.routing_retry_at(f.member, mid)
    assert round_["answered_by"]["resident_id"] == f.spare
    view = family_facade.project_messages(_find_resident(f.member), [repo.message(f.member, mid)])
    assert view[0]["relay"]["routing_retry_at"] == round_["routing_retry_at"]
    assert family_facade.relay_sender((f.spare, copy["message_id"]), copy) == f.steward
    assert family_facade.relay_holder(f.facade, f.message)[1] == (f.steward, outer["message_id"])
    assert family_facade.relay_holder(f.member, mid)[1] == (f.spare, copy["message_id"])

    # A fresh assignment may cite the Steward's own earlier assignment in
    # this facade while quoting the missing-material receipt.
    missing = _message("agent", "Missing materials", f.member)
    repo.append_message(f.member, missing)
    followup = run("DeliverMessage", {
        "resident_id": f.member, "business_ref": family_facade.relay_mark(f.member, mid),
        "message": {"content_parts": [{"type": "text", "text": "Continue with the supplied materials"}],
                    "quote": {"message_id": missing["message_id"]}},
    }, actor=f.steward).raise_for_error()
    args = {"resident_id": f.member, "message_id": followup["message_id"], "member_id": f.spare}
    continued = run("RelayRequest", args, actor=ACTOR).raise_for_error()
    assert continued["status"] == "relayed"
    assert run("RelayRequest", args, actor=ACTOR).raise_for_error()["message_id"] == continued["message_id"]
    received = repo.message(f.spare, continued["message_id"])
    assert received["author_id"] == f.steward
    assert received["content_parts"] == repo.message(f.member, followup["message_id"])["content_parts"]
    assert family_facade.relay_holder(f.member, mid)[1] == (f.spare, copy["message_id"])

    # Seed a withdrawn source without letting the fixture router consume it.
    cancelled = _message("user", "Withdraw this", f.steward)
    repo.append_message(f.member, cancelled)
    repo.set_input_state(f.member, cancelled["message_id"], "queued")
    repo.set_input_state(f.member, cancelled["message_id"], "cancelled")
    stale = _message("user", "Late continuation", f.steward)
    stale["origin"] = message_origin(f.steward, initiated_by=f.steward)
    stale["business_ref"] = family_facade.relay_mark(f.member, cancelled["message_id"])
    repo.append_message(f.member, stale)
    repo.set_input_state(f.member, stale["message_id"], "queued")
    with pytest.raises(PermissionError, match="来源已撤回"):
        family_facade.relay_sender((f.member, stale["message_id"]), stale)

    # A copy claiming the outer author's identity still requires the exact
    # parent link. A business reference to a different holder cannot grant it.
    original = repo.message(f.facade, f.message)
    invalid = _message("user", "changed content", original["author_id"])
    invalid["business_ref"] = request["business_ref"]
    repo.append_message(f.member, invalid)
    repo.set_input_state(f.member, invalid["message_id"], "queued")
    with pytest.raises(PermissionError, match="来源关联已失效"):
        family_facade.relay_sender((f.member, invalid["message_id"]), invalid)


def test_nested_reply_resolves_outward_writer_through_saved_relay_not_quote_excerpt(relay_family):
    from tests.support.cross_owner_storage_test_support import ACTOR
    from management_portal.society_service import relay_domain

    f = relay_family
    f.nest()
    repo = resident_conversation_stream.get_repository()
    outbound = _message("agent", "Who wrote this?", f.facade)
    outbound.update(recipients=[{"kind": "user", "id": EXTERNAL}],
                    origin=message_origin(f.facade, initiated_by=f.spare))
    repo.append_message(f.facade, outbound)
    original = _message("user", "Not me; ownership remains unknown.", EXTERNAL)
    original["quote"] = {"message_id": outbound["message_id"], "author_id": f.facade, "text": "Who wrote this?"}
    repo.append_message(f.facade, original)
    repo.set_input_state(f.facade, original["message_id"], "queued")
    assert family_facade.quoted_member(_find_resident(f.facade), original) == f.member
    first = relay_domain.relay_message(f.facade, original["message_id"], f.member, ACTOR)
    copy = repo.message(f.member, first["message_id"])
    assert "message_id" not in copy["quote"]  # The display excerpt stays immutable.
    inner = _find_resident(f.member)
    assert family_facade.quoted_member(inner, copy) == f.spare
    # A quote excerpt lacks a local identity. Projection must still follow
    # the accepted incoming link, while unrelated inputs stay with the Router.
    waiting = [dict(copy), {**copy, "message_id": "msg_unlinked"}]
    projected = family_facade.project_messages(inner, waiting, input_states={
        message["message_id"]: "queued" for message in waiting
    })
    assert projected[0]["relay"]["resident_id"] == f.spare
    assert projected[1]["relay"]["state"] == "routing"
    assert family_facade.quoted_member(inner, {**copy, "author_id": "unrelated"}) == ""
    assert family_facade.quoted_member(inner, {**copy, "content_parts": []}) == ""
    assert family_facade.quoted_member(inner, {**copy, "message_id": "msg_unlinked"}) == ""
    event = SimpleNamespace(type="resident.message_received", subject_resident_id=f.member,
                            payload={"resident_id": f.member, "message_id": copy["message_id"], "direct_member_id": f.spare})
    view = {"function_blocks": [{"id": f.inner_id, "family": {"facade": f.member, "members": [f.spare]},
             "elements": [{"id": EFFECT, "kind": "component", "key": "router"}]}]}
    args = dict(resident_id=f.member, message_id=copy["message_id"], member_id=f.spare)
    c = _family_note_context(view, EFFECT, "RelayRequest", args,
            InstructionContext(caller=EXTERNAL, entry="lineage"), lineage_id=inner["lineage_id"], event=event)
    assert c.caller == f.member
    second = relay_domain.relay_message(f.member, copy["message_id"], f.spare, c.caller)
    assert second["status"] == "relayed"
    received = repo.message(f.spare, second["message_id"])
    assert received["author_id"] == EXTERNAL
    assert received["content_parts"] == original["content_parts"]
    assert relay_domain.relay_message(f.member, copy["message_id"], f.spare, c.caller) == second

