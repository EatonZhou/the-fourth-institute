""":module: execution.persistence"""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

from management_portal.distribution.database import read_snapshot
from management_portal.execution.agent_data.data_segments import read_segments
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.harness import reference_index
from management_portal.execution.providers.codex.history import response_items_from_segments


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
