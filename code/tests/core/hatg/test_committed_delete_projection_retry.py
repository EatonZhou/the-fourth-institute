"""Committed deletion recovery after its permission target has gone.

:module: isa.instructions
:design: decision_898b8911a2ff
"""

from tests.support.isa_test_support import installed_instruction_store
from management_portal.hatg import routing
from management_portal.permission_system.facts import collect_portal_facts
from management_portal.society_service.resident.resource_projection import ResidentResourceProjectionWorker
from tests.support.isa_test_support import run
from tests.support.paper_research_deleted_test_support import ACTOR, owners, prepare


def test_deleted_target_allows_only_exact_committed_projection_recovery(owners, monkeypatch):
    _, create = prepare(owners, monkeypatch)
    target = create("Disposable deletion")
    resident = target["resident_id"]
    arguments = {"lineage_id": target["lineage_id"],
                 "operations": [{"op": "delete", "kind": "resident", "id": resident}]}
    instruction = "ApplyLineageChanges"
    key = "delete-with-pending-projection"
    owners.permissions.instance.sync(collect_portal_facts(owners.resource))
    owners.permissions.grant(ACTOR, resident, "@admin")
    confirmations = []
    confirm = ResidentResourceProjectionWorker.confirm_tombstone

    def lose_first_ack(worker, resident_id, *args, **kwargs):
        result = confirm(worker, resident_id, *args, **kwargs)
        if resident_id == resident:
            confirmations.append(resident_id)
            if len(confirmations) == 1:
                raise OSError("lost confirmation after tombstone publication")
        return result

    monkeypatch.setattr(ResidentResourceProjectionWorker, "confirm_tombstone", lose_first_ack)
    initial = run(instruction, arguments, actor=ACTOR, key=key)
    assert initial.error["code"] == "instruction.projection_pending"
    assert initial.error["commit_state"] == "committed"
    store = routing.kernel_for("lineage", required=True).store
    pending = store.get(initial.instruction_id)
    for actor, retry_key, version in ((ACTOR, "new-key", None), ("other_user", key, None), (ACTOR, key, 2)):
        refusal = run(instruction, arguments, actor=actor, key=retry_key, version=version)
        assert refusal.error["code"] == "instruction.forbidden"
        assert refusal.error["commit_state"] == "not_committed"
        assert store.get(initial.instruction_id) == pending
    changed = {**arguments, "operations": 2 * arguments["operations"]}
    assert run(instruction, changed, actor=ACTOR, key=key).error["code"] == "instruction.forbidden"
    invalid = run(instruction, {**arguments, "unknown_field": True}, actor=ACTOR, key=key)
    assert invalid.error["code"] == "instruction.invalid_arguments"
    recovered = run(instruction, arguments, actor=ACTOR, key=key)
    assert recovered.status == "committed" and recovered.replayed, recovered
    assert recovered.instruction_id == initial.instruction_id
    assert confirmations == [resident, resident]
    assert store.get(initial.instruction_id)["error"] is None
    assert run(instruction, arguments, actor=ACTOR, key=key).error["code"] == "instruction.forbidden"


def test_revocation_does_not_replay_a_stored_uncommitted_failure():
    from dataclasses import replace
    from management_common.portal.database import portal_database
    from management_portal.hatg.kernel import InstructionKernel
    from tests.support.hatg_isa_kernel_test_support import CONTEXT, FakeExecution, scheduler_call

    service = FakeExecution()
    service.failures.append(ValueError("business fields rejected"))
    def no_projection(*_):
        raise AssertionError("uncommitted operation cannot recover a projection")
    binding = replace(service.binding(), recover_projections=no_projection)
    store = installed_instruction_store(portal_database(schema="uncommitted_retry"))
    admitted = InstructionKernel(binding, store=store, authorize=lambda *_: None)
    call = scheduler_call(idempotency_key="failed-before-commit")
    first = admitted.execute(call, CONTEXT)
    assert first.error["commit_state"] == "not_committed"
    saved = store.get(first.instruction_id)

    def revoked(*_):
        raise PermissionError("no permission")
    denied = InstructionKernel(binding, store=store, authorize=revoked).execute(call, CONTEXT)
    assert denied.error["code"] == "instruction.forbidden" and not denied.replayed
    assert store.get(first.instruction_id) == saved
    assert len(service.calls) == 1
