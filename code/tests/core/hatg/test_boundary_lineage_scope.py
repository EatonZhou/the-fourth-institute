"""Canonical source membership is checked again at the definition commit.

:module: lineage.service
"""
from types import SimpleNamespace

import pytest

from management_portal.hatg.catalog import instruction_catalog
from management_portal.hatg.contracts import InstructionError
from management_portal.society_service.lineage import definition_scope as scope
from management_portal.society_service.lineage import program_edits as lineage_program_edits
from tests.support.isa_test_support import ACTOR, ok, run
from tests.support.lineage_lifecycle_test_support import lineage, resident, graph, future_creation_store  # noqa: F401


def test_source_arguments_are_required():
    """源作用域指令要求显式提供 lineage_id"""
    catalog = instruction_catalog()
    for name in scope.SOURCE_ARGUMENTS:
        assert next(p for p in catalog[name].parameters if p.name == 'lineage_id').required


def test_wrong_source_rejected_before_resident_mutation(lineage):
    """源 Lineage 不匹配时拒绝修改 Resident"""
    rid = resident(lineage, 'Protected source')
    other = ok('CreateLineage', {'title': 'Other', 'project_id': 'project_test'}, key='other')['lineage_id']
    result = run('UpdateResident', {'lineage_id': other, 'resident_id': rid, 'title': 'Wrong'})
    assert result.error['code'] == 'instruction.invalid_arguments'
    assert ok('GetResident', {'resident_id': rid})['resident']['title'] == 'Protected source'

def test_resident_description_edits_preserve_identity_and_allow_clearing(lineage):
    """从 Resident 身份读写说明，保留名称并允许清除说明。"""
    rid = resident(lineage, 'Unchanged title')
    target = {'lineage_id': lineage, 'resident_id': rid}
    result = ok('UpdateResident', {**target, 'description': 'Changes the Resident explanation.'})
    assert result['resident']['title'] == 'Unchanged title'
    assert result['resident']['description'] == 'Changes the Resident explanation.'
    assert ok('GetResident', {'resident_id': rid})['resident']['description'] == 'Changes the Resident explanation.'
    cleared = ok('UpdateResident', {**target, 'description': ''})
    assert cleared['resident'].get('description', '') == ''


def test_concurrent_source_removal_is_rechecked_under_commit_lock(lineage):
    """提交锁内重新检查并发移除的源对象并回滚修改"""
    component = ok('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [
        {'op': 'create', 'kind': 'component', 'value': {
            'kind': 'event_source', 'config': {'event_type': 'manual.triggered'}}},
    ]})['created_ids'][0]
    args = {'lineage_id': lineage, 'object_ids': [component]}
    inv = SimpleNamespace(argument=lambda name: args.get(name))

    def delayed_handler(_):
        # A concurrent write runs with its own invocation context.
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool:
            pool.submit(lineage_program_edits.delete_lineage_program_component, lineage, {'component_id': component}, ACTOR).result()
        lineage_program_edits.create_lineage_program_component(lineage, {'kind': 'event_source',
            'config': {'event_type': 'manual.triggered'}}, ACTOR)
    with pytest.raises(InstructionError, match='对象不属于'):
        scope.guard_source_scope('MoveLineageObjects', delayed_handler)(inv)
    assert graph(lineage)['program']['components'] == []


def test_delete_replay_uses_tombstone_after_source_lineage_deleted(lineage):
    """删除源团队后，另一次删除请求仍能按原归属确认清理。"""
    target = resident(lineage, 'Deleted')
    args = {'lineage_id': lineage, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': target}]}
    assert target in ok('ApplyLineageChanges', args, key='initial-delete')['deleted_ids']
    ok('DeleteLineage', {'lineage_id': lineage})
    assert ok('ApplyLineageChanges', args, key='confirm-delete')['deleted_ids'] == [target]


@pytest.mark.parametrize('already_deleted', [False, True])
def test_delete_replay_cannot_bypass_wrong_or_active_source(lineage, already_deleted):
    """其他团队的活跃成员和墓碑都不能作为本团队的删除目标。"""
    target = resident(lineage, 'Protected')
    other = ok('CreateLineage', {'title': 'Other', 'project_id': 'project_test'})['lineage_id']
    operations = [{'op': 'delete', 'kind': 'resident', 'id': target}]
    if already_deleted:
        ok('ApplyLineageChanges', {'lineage_id': lineage, 'operations': operations})
    before = graph(lineage)
    result = run('ApplyLineageChanges', {'lineage_id': other, 'operations': operations})
    assert result.error
    assert graph(lineage) == before
