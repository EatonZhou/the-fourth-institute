"""Trace transformation receipts and ownership of compacted outputs.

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
