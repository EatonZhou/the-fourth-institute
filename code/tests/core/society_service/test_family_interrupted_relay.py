"""Ordinary handoffs reconcile the original delivery after owner interruption.

:module: platform.core
"""
import pytest

from management_portal.hatg import routing
from management_portal.hatg.contracts import InstructionCall, InstructionContext
from management_portal.society_service.family import facade as family_facade, role_intake as family_quota; from management_portal.society_service import outward_messages
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, message_contract as resident_message_contract
from management_portal.society_service.resident.record_domain import find_resident
from tests.support.family_quota_test_support import quota_family, team, owners, ACTOR, _account  # noqa: F401


@pytest.mark.parametrize("boundary", ["before_intake", "after_intake", "after_link", "cancelled"])
def test_same_call_recovers_once_at_each_commit_boundary(quota_family, monkeypatch, boundary):
    f = quota_family
    f.accounts[:] = [_account("one", 90)]
    repo = resident_conversation_stream.get_repository()
    kernel = routing.kernel_for("lineage", required=True)
    arguments = {"resident_id": f.facade, "message_id": f.message, "member_id": f.member}
    call = InstructionCall.from_payload({"instruction": "RelayRequest", "arguments": arguments,
                                        "idempotency_key": "interrupted-handoff"})
    context = InstructionContext(ACTOR, "web")
    original = outward_messages.deliver_to_resident
    delivered = []
    class Crash(BaseException):
        pass
    def interrupt(*args, **kwargs):
        if boundary in {"before_intake", "cancelled"}:
            raise Crash()
        result = original(*args, **kwargs)
        delivered.append(result["message_id"])
        raise Crash()
    with monkeypatch.context() as patch:
        if boundary == "after_link":
            patch.setattr(kernel.store, "finish", lambda *a, **k: (_ for _ in ()).throw(Crash()))
        else:
            patch.setattr(outward_messages, "deliver_to_resident", interrupt)
        member_mid = resident_message_contract.derived_message_identity(
            "family-relay", f.facade, f.message, f.member)
        with pytest.raises(Crash):
            kernel.execute(call, context)
    instruction_id = kernel.store.find_instruction_id(caller=ACTOR, instruction=call.instruction,
                                                      request_key=call.idempotency_key)
    kernel.store.settle_interrupted(now="2026-11-04T00:00:00Z")
    if boundary == "cancelled":
        repo.set_input_state(f.facade, f.message, "cancelled")
    if boundary in {"after_intake", "after_link"}:
        f.accounts[:] = [_account("one", 1)]
        monkeypatch.setattr(outward_messages, "deliver_to_resident",
            lambda *a, **k: pytest.fail("accepted input must be read, not delivered again"))
    # Effect recovery supplies the same execution ID, ordinary API retries
    # may supply a fresh ID. Both must keep the same original receipt.
    result = kernel.execute(call, context, instruction_id=instruction_id)
    if boundary == "before_intake":
        assert result.error["commit_state"] == "unknown"
        assert repo.message(f.member, member_mid) is None
        return
    assert result.status == "committed", result.error
    assert result.instruction_id == instruction_id
    if boundary == "cancelled":
        assert result.result["status"] == "withdrawn"
        assert repo.message(f.member, member_mid) is None
    else:
        assert result.result["message_id"] == member_mid
        assert repo.message(f.member, member_mid) is not None
        link = family_facade.relay_links(find_resident(f.facade))[f.message]
        assert (link["resident_id"], link["message_id"]) == (f.member, member_mid)
    again = kernel.execute(call, context)
    assert again.status == "committed" and again.instruction_id == instruction_id
    assert again.result == result.result


@pytest.mark.parametrize("flag", ["reassign", "recover", "notice", "quota_reviewed", "scope_reviewed", "scope_gap"])
def test_recovery_does_not_reexecute_other_relay_protocols(flag):
    from tests.support.isa_test_support import run

    refused = run('RelayRequest', {'resident_id': 'resident_111111111111',
        'message_id': 'msg_1111111111111111', 'member_id': 'resident_222222222222', flag: True})
    assert refused.error['code'] == 'instruction.invalid_arguments'
    assert flag in refused.error['message']


def test_accepted_copy_survives_lost_link_and_late_router_failure(quota_family, monkeypatch):
    from management_common.clock import utc_now_iso
    from management_portal.society_service import relay_domain
    from management_portal.society_service.family import recovery, relay_protocol

    f = quota_family
    f.accounts[:] = [_account("one", 90)]
    repo = resident_conversation_stream.get_repository()
    original = outward_messages.deliver_to_resident
    copies = []

    def lose_receipt(*args, **kwargs):
        copies.append(original(*args, **kwargs)["message_id"])
        raise RuntimeError("lost after member intake")

    with monkeypatch.context() as lost:
        lost.setattr(relay_protocol, "_complete_relay", lambda *args: None)
        lost.setattr(outward_messages, "deliver_to_resident", lose_receipt)
        with pytest.raises(RuntimeError, match="lost after member intake"):
            relay_domain.relay_message(f.facade, f.message, f.member, ACTOR)
    [copy] = copies
    assert repo.message(f.member, copy)
    assert not family_facade.relay_links(find_resident(f.facade), [f.message])
    monkeypatch.setattr(outward_messages, "deliver_to_resident", lambda *a, **kw: pytest.fail("duplicate delivery"))
    with pytest.raises(ValueError, match="已有转交副本"):
        relay_domain.relay_message(f.facade, f.message, "", ACTOR, notice=True)
    recovery.routing_failed({"occurred_at": utc_now_iso(), "payload": {
        "resident_id": f.facade, "message_id": f.message}}, "late router failure")
    assert repo.input_state(f.facade, f.message)["state"] == "completed"
    assert family_facade.relay_source_of(f.member, copy) == (f.facade, f.message)
    assert relay_domain.relay_message(f.facade, f.message, f.member, ACTOR)["message_id"] == copy
