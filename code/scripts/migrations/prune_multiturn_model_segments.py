"""Preview historical unowned model messages from executions spanning provider turns."""
import argparse
import json

from management_common.portal.database import portal_database


# A model segment may also contain reasoning. Only chat messages carry a
# message identity. Determine the turn from the message itself, never from the
# last turn recorded on its execution.
CANDIDATES = """
    s.segment_type = 'model'
    AND s.metadata_json->'message'->>'role' = 'agent'
    AND s.execution_id <> ''
    AND EXISTS (SELECT FROM executions e WHERE e.execution_id=s.execution_id
                AND e.status IN ('completed', 'failed', 'cancelled'))
    AND NOT EXISTS (
        SELECT 1 FROM sequence_segments m JOIN agent_trace_ids a
          ON a.trace_sequence_id = m.sequence_id WHERE m.segment_id = s.segment_id OFFSET 0)
    AND NOT EXISTS (SELECT 1 FROM segment_relation_ids r WHERE r.source_segment_id = s.segment_id OFFSET 0)
    AND NOT EXISTS (SELECT 1 FROM segment_relation_ids r WHERE r.target_segment_id = s.segment_id OFFSET 0)
    AND coalesce(cardinality(s.compressed_source_keys), 0) = 0
    AND NOT EXISTS (
        SELECT FROM (
            SELECT unnest(compact.compressed_source_keys) AS source_key FROM segments compact
            WHERE compact.compressed_source_keys IS NOT NULL
        ) compressed WHERE compressed.source_key=s.segment_key)
    AND s.execution_id IN (
        SELECT peer.execution_id FROM segments peer
        WHERE peer.execution_id <> '' AND peer.segment_type = 'model'
          AND peer.metadata_json->'message'->>'role' = 'agent'
        GROUP BY peer.execution_id
        HAVING count(DISTINCT NULLIF(peer.metadata_json->'message'->>'provider_turn_id','')) > 1)
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true', help='Delete candidates and newly unreachable payloads')
    args = parser.parse_args()
    database = portal_database(schema='agent')
    if args.apply:
        with database.transaction() as connection:
            # References in a compaction array have no FK trigger. Serialize
            # deletion with the writers that validate and insert these arrays.
            connection.execute("LOCK TABLE segments IN EXCLUSIVE MODE")
            rows = connection.execute(
                f'DELETE FROM segments s WHERE {CANDIDATES} RETURNING segment_id, execution_id, payload_key'
            ).fetchall()
            refs = sorted({r['payload_key'] for r in rows})
            payloads = connection.execute("""
                DELETE FROM payloads p WHERE p.payload_key = ANY(%s)
                  AND NOT EXISTS (SELECT 1 FROM segments s WHERE s.payload_key = p.payload_key)
                RETURNING payload_ref
            """, (refs,)).fetchall()
    else:
        with database.readonly_snapshot() as connection:
            rows = connection.execute(
                f'SELECT segment_id, execution_id, payload_key FROM segments s WHERE {CANDIDATES}'
            ).fetchall()
            payloads = connection.execute("""
                SELECT p.payload_ref FROM payloads p WHERE p.payload_key = ANY(%s)
                  AND NOT EXISTS (SELECT 1 FROM segments s WHERE s.payload_key = p.payload_key
                                  AND NOT (s.segment_id = ANY(%s)))
            """, (sorted({r['payload_key'] for r in rows}), [r['segment_id'] for r in rows])).fetchall()
    print(json.dumps({'mode': 'apply' if args.apply else 'preview',
                      'segments': sorted(r['segment_id'] for r in rows),
                      'executions': sorted({r['execution_id'] for r in rows}),
                      'payloads': sorted(r['payload_ref'] for r in payloads)}, indent=2))


if __name__ == '__main__':
    main()
