"""Explicit release recovery preserves failures while reconciling the same deletion.

:module: lineage.service
:importance: P1
:design: decision_d19b9909a674
"""
from tests.support.directory_task_support import run_directory_tasks
import pytest
from contextlib import nullcontext
from types import SimpleNamespace
from management_portal.society_service.workflow import lineage_workflows
from management_portal.hatg.contracts import InstructionError
from tests.support.cross_owner_storage_test_support import ACTOR, PROJECT, owners
from tests.support.team_workflow_test_support import team, instruction
from tests.support.permission_test_support import Fact, enable


def test_deleted_resident_release_can_recover_a_previous_definitive_failure(monkeypatch):
    """旧删除确认已明确失败时，新恢复不能永久重放该失败幂等键。"""
    attempts = []
    args = {'resident_id': 'resident_0123456789ab', 'lineage_id': 'lineage_0123456789ab'}
    def call(actor, instruction, arguments, **options):
        assert actor == 'allowed'
        if instruction == 'GetResident':
            raise InstructionError('instruction.not_found', 'deleted')
        assert instruction == 'ApplyLineageChanges'
        assert arguments == {'lineage_id': args['lineage_id'], 'operations': [
            {'op': 'delete', 'kind': 'resident', 'id': args['resident_id']}]}
        attempts.append(options['key'])
        if len(attempts) == 1:
            raise InstructionError('instruction.invalid_arguments', 'Lineage not found', commit_state='not_committed')
        return {'resident_id': args['resident_id']}
    monkeypatch.setattr(lineage_workflows.isa_client, 'call', call)
    bindings = lineage_workflows.WorkflowBindings()
    with pytest.raises(InstructionError, match='Lineage not found'):
        bindings.delete_resident(actor='allowed', **args)
    bindings.delete_resident(actor='allowed', **args)
    assert len(set(attempts)) == 2


def test_release_does_not_replace_an_access_error_with_a_delete(monkeypatch):
    """读取权限拒绝仍原样返回，不能以恢复为由发出删除。"""
    calls = []
    def call(actor, instruction, arguments, **options):
        calls.append(instruction)
        raise InstructionError('instruction.forbidden', 'denied')
    monkeypatch.setattr(lineage_workflows.isa_client, 'call', call)
    with pytest.raises(InstructionError, match='denied'):
        lineage_workflows.WorkflowBindings().delete_resident(actor='denied',
            resident_id='resident_0123456789ab', lineage_id='lineage_0123456789ab')
    assert calls == ['GetResident']


def test_existing_resident_release_retries_definitive_graph_failure(monkeypatch):
    """清理在图提交前失败、版本未变化时，修复后也能重试而非永久重放旧错误。"""
    rid, lid = 'resident_0123456789ab', 'lineage_0123456789ab'
    attempts = []
    graph = {'revision': 7, 'nodes': [{'id': rid}], 'program': {}}
    monkeypatch.setattr(lineage_workflows, 'lineage_graph', lambda *_: graph)
    bindings = object.__new__(lineage_workflows.WorkflowBindings)
    store = SimpleNamespace(for_resident=lambda *_: [], lineage_lock=lambda *_: nullcontext())
    monkeypatch.setattr(lineage_workflows.WorkflowBindings, 'store', property(lambda _: store))
    def call(actor, instruction, arguments, **options):
        if instruction == 'GetResident':
            return {'resident': {'resident_id': rid, 'lineage_id': lid}}
        if instruction == 'ApplyLineageChanges':
            assert arguments == {'lineage_id': lid, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': rid}]}
            attempts.append(options['key'])
            if len(attempts) == 1:
                raise InstructionError('instruction.invalid_arguments', 'old directory contract', commit_state='not_committed')
            return {'deleted_ids': [rid]}
    monkeypatch.setattr(lineage_workflows.isa_client, 'call', call)
    with pytest.raises(InstructionError, match='old directory contract'):
        bindings.delete_resident(actor='allowed', resident_id=rid, lineage_id=lid)
    bindings.delete_resident(actor='allowed', resident_id=rid, lineage_id=lid)
    first, retry = attempts
    assert first != retry


def test_unregister_returns_the_authorized_graph_deletion_receipt(team, monkeypatch, record_property):
    """A committed member deletion retires its own permission target."""
    from management_common.directory.cleanup_store import get_directory_cleanup_store

    rid = team.target["resident_id"]
    lineage = team.lineage_id
    owned_workspace = team.target["owned_workspace_id"]
    perms = enable(monkeypatch)
    perms.users(ACTOR)
    perms.place(Fact("project", PROJECT), Fact("lineage", lineage, {"project": PROJECT}),
                Fact("resident", rid, {"lineage": lineage}))
    perms.grant(ACTOR, PROJECT, "@admin")
    real_call = lineage_workflows.isa_client.call
    deletions = []

    def observe(actor, name, args, **options):
        if name == "ApplyLineageChanges":
            deletions.append((actor, args))
        return real_call(actor, name, args, **options)

    monkeypatch.setattr(lineage_workflows.isa_client, "call", observe)
    args = {"resource_id": rid}
    store = get_directory_cleanup_store()
    denied = perms.deny(ACTOR, rid, "ApplyLineageChanges:delete_resident.resident_id")
    refused = instruction(team, "UnregisterResource", args, key="member-refused")
    assert refused.error["code"] == "instruction.forbidden"
    assert refused.error["commit_state"] == "not_committed"
    assert not store.status(owner_id=rid)
    assert instruction(team, "GetResident", {"resident_id": rid}).status == "committed"
    with perms.store.transaction() as connection:
        perms.store.delete(connection, where="entry_id=%s", parameters=(denied.entry_id,))
    deletions.clear()
    receipt = instruction(team, "UnregisterResource", args, key="member-cleanup")
    assert receipt.status == "committed", receipt.error
    assert receipt.result["resource_id"] == rid
    assert receipt.result["deleted"]
    assert deletions == [(ACTOR, {"lineage_id": lineage,
                                  "operations": [{"op": "delete", "kind": "resident", "id": rid}]})]
    job, = store.status(owner_id=rid)
    assert job["operation_id"] == f"identity-retirement:{rid}"
    assert job["actor"] == ACTOR
    record_property("resource_id", rid)
    record_property("unregister_receipt", receipt.instruction_id)
    run_directory_tasks(store, cleanup_id=job["cleanup_id"])
    completed, = store.status(owner_id=rid)
    assert completed["status"] == "completed"
    assert completed["cleanup_id"] == job["cleanup_id"]
    assert instruction(team, "GetResident", {"resident_id": rid}).error["code"] == "instruction.not_found"
    assert instruction(team, "ResolveResource", {"address": owned_workspace}).error["code"] == "instruction.not_found"
    assert store.status(owner_id=owned_workspace) == []
    retry = instruction(team, "UnregisterResource", args, key="member-cleanup")
    assert retry.error["code"] in {"instruction.forbidden", "instruction.not_found"}
    assert len(deletions) == 1
    assert [row["cleanup_id"] for row in store.status(owner_id=rid)] == [job["cleanup_id"]]
