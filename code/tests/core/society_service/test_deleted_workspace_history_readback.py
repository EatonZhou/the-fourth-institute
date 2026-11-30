"""Real v31 historical reads use identity facts without surviving runtime paths.

:module: resident.workspace-memory
:design: decision_d19b9909a674, decision_d918ebebc062
"""

from tests.support.deleted_workspace_history_readback_test_support import DELETED, RID, sparse_history
import pytest

from management_portal.society_service.resident import directory_domain as resident_directory_domain





def test_sparse_deleted_history_uses_explicit_id_read_and_keeps_trace(sparse_history):
    """已删除的 Resident 只能按 ID 显式读取历史记录，trace 保持不变

    :design-point:"""
    fixture = sparse_history
    with pytest.raises(KeyError):
        fixture.catalog.get(RID)
    assert fixture.store.all_residents() == []
    assert fixture.store.residents_by_id([RID]) == []
    assert fixture.store.residents_for_lineage("lineage_333333333333") == []
    historical = fixture.catalog.get(RID, include_deleted=True)
    assert fixture.catalog.get_historical(RID) == historical
    assert historical["deleted_at"] == DELETED
    assert historical["deleted_by"] == "sample_admin"
    assert historical["title"] == "Known historical title"
    assert historical["workspace_bindings"] == []
    assert "lineage_id" not in historical
    assert "workspace_path" not in historical
    assert fixture.agents.trace_sequence_id(RID) == fixture.trace
    assert fixture.agents.trace_length(RID) == fixture.trace_length == 1


def test_sparse_deleted_resource_content_does_not_invent_backend(sparse_history):
    """已删除 Resident 的资源内容保留标题与消息数，后端留空

    :design-point:"""
    fixture = sparse_history
    content = resident_directory_domain.get_resident_resource_projection(RID)
    assert content["resident_id"] == RID
    assert content["title"] == "Known historical title"
    assert content["user_message_count"] == 1
    assert content["backend"] == ""
    assert fixture.agents.trace_sequence_id(RID) == fixture.trace
    assert fixture.agents.trace_length(RID) == fixture.trace_length


def test_deleted_resource_history_survives_real_read_dispatch_without_membership(sparse_history):
    """The real ResourceService RPC route can read history after its Lineage is gone."""
    from management_portal.society_service import server

    result = server._execute_read_domain_call({
        'domain': 'resident', 'name': 'get_resident_resource_projection',
        'args': [RID], 'kwargs': {},
    })
    assert result['resident_id'] == RID
    assert result['user_message_count'] == 1
    assert result['recent_activity'][0]['content'] == 'Stored historical evidence'
    assert sparse_history.catalog.get_historical(RID)['deleted_at'] == DELETED
    assert sparse_history.store.all_residents() == []
    assert sparse_history.agents.trace_length(RID) == sparse_history.trace_length
    # Running/session reads still reject the deleted identity.
    with pytest.raises(KeyError):
        server._execute_read_domain_call({
            'domain': 'resident', 'name': 'get_resident_session_projection',
            'args': [RID], 'kwargs': {'actor': 'sample_admin'},
        })
