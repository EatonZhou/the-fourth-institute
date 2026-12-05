""":module: execution.persistence"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Barrier

from management_portal.distribution.database import read_snapshot
from management_portal.execution.agent_data.data_segments import read_segments
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.harness import reference_index
from management_portal.execution.providers.codex.history import response_items_from_segments
from scripts.migrations import compact_snapshot_payloads as migration


def test_two_concurrent_snapshots_share_items_and_keep_native_history():
    data = AgentDataStore()
    handle = 'ha1_' + 'a' * 64
    user_item = {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': handle}]}
    barrier = Barrier(2)

    def record(index):
        replacement = [user_item, {'type': 'compaction', 'encrypted_content': f'ZZ{index}=='}, user_item]
        barrier.wait(timeout=10)
        identity = data.put_segment(segment_type='compaction', content={'replacement_history': replacement},
                                    content_type='application/json')
        assert response_items_from_segments([data.segment(identity)]) == replacement
        return identity

    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(record, [1, 2]))
    with read_snapshot() as source:
        exported = source.rows('agent', 'payloads', predicates={'payload_ref': {data.segment(ids[0])['content_ref']}})
        assert json.loads(exported[0]['body']) == data.segment(ids[0])['content']
    with data.database.readonly_snapshot() as c:
        assert [r['segment_id'] for r in read_segments(c, ids)] == ids
        assert c.execute("""
            SELECT count(*),count(DISTINCT m.item_key) FROM compaction_parts m
            JOIN compaction_items i USING(item_key) WHERE position(%s IN i.body)>0
        """, (handle.encode(),)).fetchone()[0:2] == (4, 1)
        assert c.execute(reference_index.REFERENCE_QUERY, ([handle],)).fetchone()['handle'] == handle


def test_migration_roundtrips_original_bytes_and_only_closes_historical_tools():
    data = AgentDataStore()
    db = data.database
    # Produce the historical rows: another Segment type can own identical bytes.
    raw = b' { "before":"[", "replacement_history" : [ "\\u00e9" , null, { "n":1.20e+04 } ], "after": 1 } '
    snapshot = data.put_segment(segment_type='input', content=raw, content_type='application/json')
    same = data.put_segment(segment_type='input', content=raw, content_type='text/plain')
    with db.transaction() as c:
        c.execute("UPDATE segments SET segment_type='compaction' WHERE segment_id=%s", (snapshot,))
        c.execute("DROP VIEW payloads_read")
        c.execute("DROP TABLE compaction_parts,compaction_items")
        c.execute("ALTER TABLE payloads ALTER COLUMN body SET NOT NULL")
        # Reconstruct the metadata that existed at the offline migration source version.
        c.execute("CREATE TABLE agent_store_meta(key text PRIMARY KEY, value text NOT NULL)")
        c.execute("INSERT INTO agent_store_meta VALUES ('schema','tfi.agent-data.v19')")
        migration.install(c)
        migration.install(c)
        assert c.execute("SELECT value FROM agent_store_meta WHERE key='schema'").fetchone()[0] == 'tfi.agent-data.v20'
    for execution, state in [('ended', 'completed'), ('active', 'running')]:
        data.ensure_agent('test-owner')
        data.begin_execution(execution_id=execution, agent_id='test-owner', actor_ref='test-owner',
                             provider='codex', started_at='2026-10-01T10:00:00Z')
        if state == 'completed':
            data.finish_execution(execution, status=state, finished_at='2026-10-01T11:00:00Z')
    for identity, execution, owner, start in (
        ('old', 'ended', 'test-owner', '2026-10-01'), ('live', 'active', 'test-owner', '2026-10-01'),
        ('foreign', 'ended', 'someone-else', '2026-10-01'), ('later', 'ended', 'test-owner', '2026-10-09'),
        (migration.UNBOUND[0], '', 'resident_484cf98ff00c', '2026-08-23'),
        ('unbound', '', 'test-owner', '2026-08-23'),
    ):
        data.put_segment(segment_id=identity, segment_type='tool', content='tool request', status='running',
                         execution_id=execution, created_by_agent_id=owner, started_at=start + 'T10:05:00Z')
    with db.readonly_snapshot() as c:
        preview = migration.measure(c)
        assert preview['historical_running_tools'] == 2
        assert preview['item_occurrences'] == 3
    assert migration.convert(db) == {'converted_payloads': 1, 'closed_tools': 2}
    assert migration.convert(db) == {'converted_payloads': 0, 'closed_tools': 0}
    assert data.segment(same)['content'].encode() == raw
    migrated = data.segment(snapshot)
    assert migrated['content'] == json.loads(raw)
    assert migrated['content_sha256'] == sha256(raw).hexdigest()
    assert data.segment('old')['metadata']['terminal_reason'] == 'execution_ended_without_tool_result'
    assert data.segment(migration.UNBOUND[0])['status'] == 'failed'
    for identity in ('live', 'foreign', 'later', 'unbound'):
        assert data.segment(identity)['status'] == 'running'
