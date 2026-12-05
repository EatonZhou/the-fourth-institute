"""Transformation receipts and ownership of compacted trace segments.

:design: decision_b1ab45c4b3ec
:module: execution.persistence
"""


def test_shared_edge_keeps_both_trace_receipts():
    """同一对片段在两条轨迹发生转换时，各自保留发生位置。"""
    from management_portal.execution.agent_data.data_store import AgentDataStore

    store = AgentDataStore()
    source = store.put_segment(segment_type="input", content="shared")
    for agent in ("trace-owner", "fork-owner"):
        store.append_agent_segments(agent, [source], actor_ref="fixture")
        store.transform_agent_segments(
            agent, [source], segment_id="target", operation_id="op", operation_type="transform",
            content="prepared", actor_ref="fixture",
        )
    snapshots = [store.context_evidence_snapshot(a)["transformations"] for a in ("trace-owner","fork-owner")]
    assert all(len(rows) == 1 and rows[0]['sources'][0]['segment_id'] == source for rows in snapshots)
    assert snapshots[0][0]['receipt_id'] != snapshots[1][0]['receipt_id']


def test_compaction_only_ownership_survives_delivery_audit():
    """只由压缩快照保留的输出在恢复投递与架构审计中都算有归属。"""
    from management_portal.execution.agent_data.data_store import AgentDataStore
    from scripts.check_portal_architecture import observe_segment_ownership

    store, agent, execution = AgentDataStore(), "owner", "interrupted"
    store.begin_execution(execution_id=execution, agent_id=agent, actor_ref="test", provider="codex",
                          started_at="2026-09-01T00:00:00Z")
    def output(turn):
        return store.put_segment(segment_type="model", content=turn, created_by_agent_id=agent, execution_id=execution,
                                 metadata={"message":{"role":"agent","message_id":turn,"provider_turn_id":turn}})
    held = output("first")
    output("second")
    store.finish_execution(execution, status="cancelled")
    store.put_segment(segment_type="compaction", content="summary", compressed_source_ids=[held])
    assert [row["output_id"] for row in store.undelivered_interrupted_outputs(agent,execution)] == ["second"]
    assert observe_segment_ownership()["unowned_segments"] == 1
