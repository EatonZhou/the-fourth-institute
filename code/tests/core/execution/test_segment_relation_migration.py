"""Conversion of legacy AgentData edges and position receipts.

:design: decision_b1ab45c4b3ec
:module: execution.persistence
"""
import json

import pytest

from management_common.portal.database import portal_database
from scripts.migrations.compact_segment_relations import migrate


def test_migration_keeps_positions_and_attribution_and_retries_atomically():
    """迁移保留多来源、多轨迹回执与历史补录，遇到断链时整笔回滚。"""
    with portal_database(schema='relation_migration_fixture').install_schema() as c:
        assert migrate(c) == {"state": "empty"}
        c.executescript("""
            CREATE TABLE segments(segment_id text PRIMARY KEY, segment_type text, execution_id text, content_ref text);
            CREATE TABLE segment_relations(
                relation_id text PRIMARY KEY, relation_type text CHECK(relation_type IN ('compressed_from','transformed_from')),
                source_segment_id text REFERENCES segments, target_segment_id text REFERENCES segments,
                operation_id text, operation_type text, operation_version text, created_at timestamptz, actor_ref text,
                metadata_json jsonb, UNIQUE(relation_type,source_segment_id,target_segment_id,operation_id));
            CREATE TABLE agent_operations(operation_id text PRIMARY KEY,kind text,agent_id text,session_ref text,
                                               created_at timestamptz,data_json jsonb);
            INSERT INTO segments VALUES ('a','model','e','payload_aaa'),('b','input','e','payload_bbb'),
                                        ('c','compaction','e','payload_ccc'),('t','input','e','payload_ttt');
            INSERT INTO segment_relations
                SELECT 'old-' || segment_id, 'compressed_from',segment_id,'c','e','provider.compact','1',now(),'model','{}'
                FROM segments WHERE segment_id<>'t';
            INSERT INTO segment_relations
                SELECT 'transform-' || segment_id, 'transformed_from',segment_id,'t','op','compose','historic',
                       now(),'observer','{"backfill":true}' FROM segments WHERE segment_id IN ('a','b');
        """)
        at = "2026-10-01T00:00:00.123Z"
        receipt = {"schema": "tfi.trace-transformation.v1", "operation_id": "op", "operation_type": "compose",
                   "recorded_at": at, "trace_id": "seq", "execution_id": "e", "target_segment_id": "t",
                   "target_ordinal": 3, "sources": [
                       {"segment_id": "b", "ordinal": 3, "message_id": "original-message", "content_sha256": "bbb"},
                       {"segment_id": "a", "ordinal": 7, "message_id": "", "content_sha256": "aaa"}]}
        for agent in ("first", "fork"):
            c.execute("""INSERT INTO agent_operations VALUES (%s,'trace_transformation',%s,'',%s,%s)""",
                      (agent+'-receipt', agent, at, json.dumps({**receipt, "trace_id": agent+'-trace'})))
        c.execute("UPDATE segments SET content_ref='payload_invalid' WHERE segment_id='b'")
        with pytest.raises(ValueError, match='digest'), c.raw.transaction():
            migrate(c)
        assert c.execute("SELECT count(*) FROM segment_relations").fetchone()[0] == 5
        c.execute("UPDATE segments SET content_ref='payload_bbb' WHERE segment_id='b'")
        c.execute("""INSERT INTO agent_operations VALUES ('tag','subscription_native_link','agent','',now(),
                     '{"schema":"v1","nested":{"schema":"opaque"}}')""")
        assert migrate(c) == {"state": "migrated", "compressed_edges": 3, "receipts": 2, "format_tags": 1}
        assert c.execute("SELECT compressed_source_ids FROM segments WHERE segment_id='c'").fetchone()[0] == ['a','b','c']
        row = c.execute("SELECT * FROM segment_relations WHERE source_segment_id='b'").fetchone()
        assert row['operation_version'] == 'historic' and row['metadata_json'] == {"backfill": True}
        for agent in ("first", "fork"):
            assert row['trace_positions'][agent][agent+'-receipt'] == {
                'source': {'ordinal': 3, 'message_id': 'original-message'}, 'trace_id': agent+'-trace',
                'recorded_at': at, 'execution_id': 'e', 'target_ordinal': 3}
        assert c.execute("SELECT data_json FROM agent_operations").fetchone()[0] == {"nested": {"schema": "opaque"}}
        assert migrate(c) == {"state": "current"}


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


def test_compaction_only_ownership_survives_delivery_audit_and_pruning(monkeypatch):
    """只由压缩快照保留的输出在恢复投递、架构审计与离线清理中都算有归属。"""
    import sys

    from management_portal.execution.agent_data.data_store import AgentDataStore
    from scripts.check_portal_architecture import observe_segment_ownership
    from scripts.migrations import prune_multiturn_model_segments as prune

    store, agent, execution = AgentDataStore(), "owner", "interrupted"
    store.begin_execution(execution_id=execution, agent_id=agent, actor_ref="test", provider="codex",
                          started_at="2026-09-01T00:00:00Z")
    def output(turn):
        return store.put_segment(segment_type="model", content=turn, created_by_agent_id=agent, execution_id=execution,
                                 metadata={"message":{"role":"agent","message_id":turn,"provider_turn_id":turn}})
    held, orphan = output("first"), output("second")
    store.finish_execution(execution, status="cancelled")
    store.put_segment(segment_type="compaction", content="summary", compressed_source_ids=[held])
    assert [row["output_id"] for row in store.undelivered_interrupted_outputs(agent,execution)] == ["second"]
    assert observe_segment_ownership()["unowned_segments"] == 1
    monkeypatch.setattr(sys,'argv',['prune','--apply'])
    prune.main()
    assert store.has_segment(held) and not store.has_segment(orphan)
