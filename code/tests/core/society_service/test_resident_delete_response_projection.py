"""ApplyLineageChanges confirms deletion without building an unused full graph view.

:module: lineage.team
:design: decision_0f57656a2acd
"""
from tests.support.resident_lifecycle_operations_test_support import task_relation
from tests.support import society_publication_test_support as pub
from unittest.mock import Mock

import pytest

from management_portal.execution.agent_data.data_store import get_agent_data_store
from management_portal.society_service.lineage import graph_edits as lineage_graph_edits, lifecycle as lineage_lifecycle, state as lineage_state; from management_portal.society_service.resident import session_backend_domain as resident_session_backend_domain, workspace_domain as resident_workspace_domain
from tests.support.isa_test_support import run
from tests.support.lineage_batch_deletion_test_support import deletion_set, future_creation_store  # noqa: F401


@pytest.mark.parametrize('delete_leader', [False, True])
def test_delete_resident_skips_unused_view_but_keeps_committed_effects(deletion_set, monkeypatch, delete_leader):
    """ApplyLineageChanges 返回精简回执并保留全部删除效果

    成员与Leader删除均不生成无用全图投影；提交删除状态、活动关系清理和持久生命周期工作，保留Agent与trace，Provider清理由worker执行。

    :module: resident.identity
    :design: decision_d19b9909a674
    :design-point:
    """
    lineage_id, leader, members, _, store = deletion_set
    lineage_lifecycle.update_lineage_metadata(lineage_id, {"leader_resident_id": leader}, "sample_admin")
    target = leader if delete_leader else members[0]
    agent_data = get_agent_data_store()
    agent = agent_data.agent(target)
    trace = agent_data.sequence_segment_ids(agent['trace_sequence_id'])
    view = Mock(side_effect=AssertionError('ApplyLineageChanges must not build a discarded full graph response'))
    monkeypatch.setattr(lineage_state, '_verified_lineage_view', view)
    release = Mock(side_effect=AssertionError('Provider cleanup must remain in the durable lifecycle worker'))
    monkeypatch.setattr(resident_session_backend_domain, 'run_backend_session_operation', release)

    result = run('ApplyLineageChanges', {
        'lineage_id': lineage_id,
        'operations': [{'op': 'delete', 'kind': 'resident', 'id': target}],
    }, key='minimal-delete-response')
    assert result.status == 'committed', result
    assert target in result.result['deleted_ids']
    assert 'lineage' not in result.result
    view.assert_not_called()
    release.assert_not_called()
    tombstone = store.resident_record(target, include_deleted=True)
    assert tombstone['deleted_at'] and tombstone['deleted_by'] == 'sample_admin'
    with pytest.raises(KeyError):
        store.resident_record(target)
    graph = store.lineage_definition(lineage_id)
    assert target not in {node['id'] for node in graph['nodes']}
    if delete_leader:
        assert graph['leader_resident_id'] in members
    else:
        assert graph['leader_resident_id'] == leader
    assert result.result['revision'] == graph['revision']
    assert agent_data.agent(target) == agent
    assert agent_data.sequence_segment_ids(agent['trace_sequence_id']) == trace
    with store.database.read() as connection:
        from management_common.state import deletions
        deletion = deletions.get(connection, 'resident', target)
        assert deletion['cause'] and deletion['parent_id'] == lineage_id
        assert not connection.execute('SELECT 1 FROM residents WHERE resident_id=%s', (target,)).fetchone()
        assert connection.execute(f"SELECT count(*) FROM {pub.tasks.table()} WHERE kind='{pub.tasks.PROJECTION}' AND state IN {pub.tasks.ACTIVE} AND cancel_requested_at IS NULL AND subject=%s", (target,)).fetchone()[0] == 0
        operation = connection.execute(f'SELECT payload_json FROM {task_relation()} WHERE resident_id=%s', (target,)).fetchone()
        task = connection.execute(
            f"SELECT payload FROM {pub.tasks.table()} WHERE kind='deletion-cleanup.society' AND task_id=%s",
            (deletion["cause"],),
        ).fetchone()
        assert any(o["resource_id"] == target for o in task["payload"]["objects"])
        assert 'SocietyService:resident' in task["payload"]["steps"]
    assert operation is None
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    cleanup = get_directory_cleanup_store().status(owner_id=target)
    assert cleanup and all(job['status'] == 'pending' for job in cleanup)


def test_deletion_receipt_excludes_unrelated_concurrent_removal(monkeypatch):
    """其他写者在定义合并期间移除的组件不计入本次删除。"""
    def merged(lineage_id, actor, edit, **options):
        original = {"function_blocks": [{"id": "concurrent"}, {"id": "removed"}]}
        outcome = edit(original)
        options["observe_candidate"]({"function_blocks": [{"id": "concurrent"}]})
        return {"revision": 3}, outcome

    monkeypatch.setattr(lineage_graph_edits, "commit_lineage_edit", merged)
    result = lineage_graph_edits.apply_lineage_changes(
        "lineage_111111111111", {"resident_ids": ["resident_222222222222"]}, "sample_admin",
        include_lineage=False,
    )
    assert result["deleted_ids"] == ["removed", "resident_222222222222"]


def test_graph_deletion_still_returns_verified_lineage(deletion_set, monkeypatch):
    """图删除仍返回验证后的 Lineage

    通用图删除接口仍返回当前已验证Lineage，不因ApplyLineageChanges精简回执而丢失其结果。

    :design: decision_4637ca4a69e2
    :design-point:
    """
    lineage_id, _, members, _, _ = deletion_set
    view = Mock(wraps=lineage_state._verified_lineage_view)
    monkeypatch.setattr(lineage_state, '_verified_lineage_view', view)
    result = lineage_graph_edits.delete_lineage_graph_objects(lineage_id, {'resident_ids': [members[0]]}, 'sample_admin')
    assert result['lineage']['lineage_id'] == lineage_id
    assert members[0] not in {node['id'] for node in result['lineage']['nodes']}
    view.assert_called_once()
