"""Preview, install or convert shared AgentData snapshot storage. Run as a Python module."""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json

from management_common.portal.database import portal_database
from management_portal.execution.agent_data.compaction_payloads import DDL, snapshot_parts, write_parts

SNAPSHOTS = """
    SELECT DISTINCT s.payload_key FROM segments s JOIN payloads p USING(payload_key)
    WHERE s.segment_type='compaction' AND coalesce(s.type_override,p.content_type)='application/json'
"""

# The historical writer ended in October 2026. The only two unbound records
# were verified independently: absence of an execution ID alone is not evidence.
UNBOUND = ('segment_16512da3e1f810315a8228aa09b53c3e', 'segment_cd4df689311a2774c2034a400bc217df')
TOOL_ROWS = """
    SELECT s.segment_key,s.execution_id,e.finished_at AS execution_ended
    FROM segments s LEFT JOIN executions e ON e.execution_id=s.execution_id
    WHERE s.segment_type='tool' AND s.status='running' AND s.started_at<'2026-10-07 00:00:00Z'
    AND ((s.execution_id<>'' AND e.agent_id=s.created_by_agent_id AND e.status='completed'
          AND e.finished_at>=s.started_at)
         OR (s.execution_id='' AND s.segment_id=ANY(%s)
             AND s.created_by_agent_id='resident_484cf98ff00c'))
"""


def install(connection):
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init',0))")
    if not installed(connection):
        connection.execute("ALTER TABLE payloads ALTER COLUMN body DROP NOT NULL")
        connection.executescript(DDL)
    connection.execute("UPDATE agent_store_meta SET value='tfi.agent-data.v20' "
                       "WHERE key='schema' AND value='tfi.agent-data.v19'")


def installed(connection):
    return connection.execute("SELECT to_regclass(current_schema()||'.payloads_read') IS NOT NULL").fetchone()[0]


def close_tools(connection):
    rows = connection.execute(f"""
        WITH historical AS ({TOOL_ROWS})
        UPDATE segments s SET status='failed',
            finished_at=coalesce(h.execution_ended,s.finished_at,s.started_at),
            metadata_json=jsonb_set(s.metadata_json,'{{terminal_reason}}',
                to_jsonb(CASE WHEN h.execution_id='' THEN 'historical_tool_without_execution_or_result'
                              ELSE 'execution_ended_without_tool_result' END))
        FROM historical h WHERE s.segment_key=h.segment_key AND s.status='running'
    """, (list(UNBOUND),))
    return rows.rowcount


def checked_parts(row):
    raw = bytes(row['body'])
    if len(raw) != row['byte_length'] or 'payload_' + sha256(raw).hexdigest() != row['payload_ref']:
        raise ValueError(f"Incorrect stored content identity for payload {row['payload_key']}")
    return snapshot_parts(raw)


def trace_input_digests(connection):
    # Use real sequence membership, including frozen ranges inherited by Forks.
    rows = connection.execute("""
        SELECT DISTINCT m.sequence_key,substr(p.payload_ref,9) AS digest FROM segments s
        JOIN sequence_member_keys m USING(segment_key) JOIN payloads p USING(payload_key)
        WHERE s.segment_type='input'
    """)
    by_trace = defaultdict(set)
    for row in rows:
        by_trace[row['sequence_key']].add(bytes.fromhex(row['digest']))
    return by_trace


def measure(connection):
    inputs = trace_input_digests(connection)
    traces = defaultdict(set)
    for row in connection.execute("""
        SELECT DISTINCT s.payload_key, m.sequence_key FROM segments s
        JOIN sequence_member_keys m USING(segment_key) WHERE s.segment_type='compaction'
    """):
        traces[row['payload_key']].add(row['sequence_key'])

    keys = [row[0] for row in connection.execute(SNAPSHOTS + " ORDER BY s.payload_key")]
    table = 'payloads_read' if installed(connection) else 'payloads'
    stats = dict(snapshot_payloads=len(keys), replacement_payloads=0, inline_other_formats=0,
                 logical_bytes=0, physical_inline_body_bytes=0, item_occurrences=0, item_bytes=0,
                 same_trace_item_matches=0, same_trace_item_match_bytes=0,
                 same_trace_text_matches=0, same_trace_text_match_bytes=0)
    seen = {}
    matched_text_in_items = set()
    for start in range(0, len(keys), 16):
        rows = connection.execute(f"""
            SELECT r.payload_key,r.payload_ref,r.byte_length,r.body,pg_column_size(p.body) AS stored
            FROM {table} r JOIN payloads p USING(payload_key) WHERE r.payload_key=ANY(%s)
        """, (keys[start:start+16],))
        for row in rows:
            parts = checked_parts(row)
            if parts is None:
                stats['inline_other_formats'] += 1
                continue
            if b''.join(parts) != bytes(row['body']):
                raise ValueError(f"Snapshot framing mismatch for payload {row['payload_key']}")
            stats['replacement_payloads'] += 1
            stats['logical_bytes'] += row['byte_length']
            stats['physical_inline_body_bytes'] += row['stored'] or 0
            member_traces = traces[row['payload_key']]
            for part in parts[1::2]:
                digest = sha256(part).digest()
                size = len(part)
                stats['item_occurrences'] += 1
                stats['item_bytes'] += size
                if digest not in seen:
                    item = json.loads(part)
                    texts = []
                    if isinstance(item, dict) and isinstance(item.get('content'), list):
                        texts = [p['text'].encode() for p in item['content'] if isinstance(p, dict)
                                 and p.get('type') == 'input_text' and isinstance(p.get('text'), str)]
                    seen[digest] = size, [(sha256(t).digest(), len(t)) for t in texts]
                if any(digest in inputs[key] for key in member_traces):
                    stats['same_trace_item_matches'] += 1
                    stats['same_trace_item_match_bytes'] += size
                for offset, (text_hash, text_size) in enumerate(seen[digest][1]):
                    if any(text_hash in inputs[key] for key in member_traces):
                        matched_text_in_items.add((digest, offset))
                        stats['same_trace_text_matches'] += 1
                        stats['same_trace_text_match_bytes'] += text_size
    stats['distinct_item_matching_text_bytes'] = sum(seen[digest][1][offset][1] for digest, offset in matched_text_in_items)
    stats['distinct_items'] = len(seen)
    stats['distinct_item_bytes'] = sum(size for size, _ in seen.values())
    stats['duplicate_item_bytes'] = stats['item_bytes'] - stats['distinct_item_bytes']
    stats['historical_running_tools'] = len(connection.execute(TOOL_ROWS, (list(UNBOUND),)).fetchall())
    if installed(connection):
        stats['physical_shared_body_bytes'] = connection.execute(
            'SELECT coalesce(sum(pg_column_size(body)),0)::bigint FROM compaction_items').fetchone()[0]
        stats['manifest_and_dictionary_relation_bytes'] = connection.execute(
            "SELECT pg_total_relation_size('compaction_parts')+pg_total_relation_size('compaction_items')").fetchone()[0]
    return stats


def convert(database):
    with database.readonly_snapshot() as c:
        if not installed(c):
            raise RuntimeError("Install the schema and activate its readers before conversion")
        keys = [r[0] for r in c.execute(SNAPSHOTS + ' AND p.body IS NOT NULL ORDER BY s.payload_key')]
    converted = 0
    for start in range(0, len(keys), 8):
        with database.transaction() as c:
            rows = c.execute("""
                SELECT p.payload_key,p.payload_ref,p.byte_length,p.body FROM payloads p
                WHERE p.payload_key=ANY(%s) AND p.body IS NOT NULL
                  AND EXISTS (SELECT FROM segments s WHERE s.payload_key=p.payload_key
                              AND s.segment_type='compaction' AND coalesce(s.type_override,p.content_type)='application/json')
                ORDER BY p.payload_key FOR UPDATE OF p
            """, (keys[start:start+8],)).fetchall()
            changed = []
            for row in rows:
                parts = checked_parts(row)
                if parts is not None:
                    write_parts(c, row['payload_key'], parts)
                    changed.append(row['payload_key'])
            if changed:
                c.execute("UPDATE payloads SET body=NULL WHERE payload_key=ANY(%s)", (changed,))
                valid = c.execute("""
                    SELECT count(*) FROM payloads_read WHERE payload_key=ANY(%s)
                    AND octet_length(body)=byte_length AND encode(sha256(body),'hex')=substr(payload_ref,9)
                """, (changed,)).fetchone()[0]
                if valid != len(changed):
                    raise ValueError("Reconstructed snapshot differs from original")
                converted += valid
    with database.transaction() as c:
        return {'converted_payloads': converted, 'closed_tools': close_tools(c)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--dry-run', action='store_true', help='Read-only full measurement (default)')
    mode.add_argument('--install-schema', action='store_true', help='Install during the shared maintenance window')
    mode.add_argument('--apply', action='store_true', help='Convert in resumable batches after new readers activate')
    args = parser.parse_args()
    database = portal_database(schema='agent')
    if args.install_schema:
        with database.transaction() as c:
            install(c)
        result = {'schema_installed': True}
    elif args.apply:
        result = convert(database)
    else:
        with database.readonly_snapshot() as c:
            result = measure(c)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
