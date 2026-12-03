"""Offline AgentData rewrite. Preview is read-only. Apply with all AgentData writers stopped."""
import argparse
import json

from management_common.agent_data_schema import AGENT_DATA_SCHEMA
from management_common.portal.database import portal_database
from management_portal.execution.agent_data import compact_keys, sequence_storage
from management_portal.execution.chat.position_index import POSITION_VIEW


def legacy_counts(c):
    return dict(c.execute("""
        SELECT count(*) AS segments,
            count(*) FILTER (WHERE p.payload_ref IS NULL OR
                s.content_sha256 IS DISTINCT FROM substr(p.payload_ref,9)) AS bad_segment_hashes,
            count(*) FILTER (WHERE s.content_type IS DISTINCT FROM p.content_type) AS type_exceptions,
            (SELECT count(*) FROM payloads WHERE payload_ref IS DISTINCT FROM 'payload_' || sha256
                OR sha256 !~ '^[0-9a-f]{64}$') AS bad_payload_hashes,
            (SELECT count(*) FROM sequence_segments) AS logical_members
        FROM segments s LEFT JOIN payloads p ON p.payload_ref=s.content_ref
    """).fetchone())


def storage_state(c):
    row = c.execute("""
        SELECT to_regclass(current_schema()||'.segments') IS NOT NULL AS installed,
               to_regclass(current_schema()||'.sequence_member_keys') IS NOT NULL AS compact
    """).fetchone()
    return 'compact' if row['compact'] else ('legacy' if row['installed'] else 'empty')


def share_historical_ranges(c):
    """Share verified physical runs without assigning ancestry to pre-receipt traces.

    Pick one permanent occurrence per Segment. Every range refers exclusively
    to such occurrences, so two old traces that overlap in both directions
    never create a reference chain. Singletons and pairs stay cheaper locally.
    """
    c.executescript("""
        WITH occurrences AS (
            SELECT block_key,ordinal,first_value(block_key) OVER by_segment AS owner,
                   first_value(ordinal) OVER by_segment AS owner_ordinal
            FROM pg_temp.original_members
            WINDOW by_segment AS (PARTITION BY segment_key ORDER BY block_key
                                  ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
        ), shared AS (
            SELECT *,ordinal - row_number() OVER (
                PARTITION BY block_key,owner,ordinal-owner_ordinal ORDER BY ordinal
            ) AS run FROM occurrences WHERE block_key<>owner
        )
        INSERT INTO sequence_prefixes
            SELECT s.sequence_key,min(m.ordinal),m.owner,min(m.owner_ordinal),count(*)
            FROM shared m JOIN sequences s ON s.tail_key=m.block_key
            GROUP BY s.sequence_key,m.owner,m.run,m.ordinal-m.owner_ordinal
            HAVING count(*)>=3;
        ANALYZE sequence_prefixes;
        CREATE TEMP TABLE shared_ordinals ON COMMIT DROP AS
            SELECT s.tail_key AS block_key, i.ordinal FROM sequence_prefixes p
            JOIN sequences s USING(sequence_key)
            CROSS JOIN LATERAL generate_series(p.first_ordinal,p.first_ordinal+p.member_count-1) i(ordinal);
        ANALYZE pg_temp.shared_ordinals;
        INSERT INTO sequence_members
            SELECT m.block_key,m.ordinal,m.segment_key FROM pg_temp.original_members m
            WHERE NOT EXISTS (
                SELECT FROM pg_temp.shared_ordinals shared
                WHERE shared.block_key=m.block_key AND shared.ordinal=m.ordinal
            );
    """)


def drop_reference(c, table, column):
    from psycopg import sql
    rows = c.execute("""
        SELECT conname FROM pg_constraint k JOIN pg_attribute a ON a.attrelid=k.conrelid
           AND a.attnum=ANY(k.conkey)
        WHERE k.conrelid=%s::regclass AND k.contype='f' AND a.attname=%s
    """, (table, column)).fetchall()
    for row in rows:
        c.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(
            sql.Identifier(table), sql.Identifier(row['conname']),
        ).as_string())


def migrate(c):
    c.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init',0))")
    state = storage_state(c)
    if state == 'compact' and c.execute("""
        SELECT 1 FROM pg_rewrite r JOIN pg_depend d
          ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
        WHERE r.ev_class='sequence_segments'::regclass AND r.rulename='_RETURN'
          AND d.refclassid='pg_class'::regclass AND d.refobjid='sequence_member_keys'::regclass
        LIMIT 1
    """).fetchone() is not None:
        # Earlier integrated candidates joined external IDs above the UNION.
        # Refresh that view in place; member blocks and its edit trigger survive.
        c.execute(sequence_storage.PUBLIC_MEMBERS_VIEW)
        return {'state': state, 'changed': True, 'refreshed_sequence_view': True}
    if state != 'legacy':
        return {'state': state, 'changed': False}
    c.execute("SET LOCAL statement_timeout=0")
    c.execute("SET LOCAL plan_cache_mode=force_custom_plan")
    c.execute("""LOCK TABLE payloads, segments, sequences, sequence_segments, chat_message_positions,
                 segment_relations, agents, agent_operations, operation_positions, chat_actor_activity IN ACCESS EXCLUSIVE MODE""")
    if c.execute("""
        SELECT 1 FROM pg_attribute WHERE attrelid='segments'::regclass
        AND attname='compressed_source_ids' AND NOT attisdropped
    """).fetchone() is None:
        raise ValueError("Run compact_segment_relations before compact_agent_traces")
    if c.execute("SELECT to_regclass(current_schema() || '.agent_artifacts')").fetchone()[0] is None:
        raise ValueError("Run migrate_agent_artifacts before compact_agent_traces")
    before = legacy_counts(c)
    if before['bad_payload_hashes'] or before['bad_segment_hashes']:
        raise ValueError(f"Cannot derive all external payload digests: {before}")
    c.executescript("""
        ALTER TABLE payloads DROP COLUMN sha256,
            ADD COLUMN payload_key bigint GENERATED BY DEFAULT AS IDENTITY UNIQUE;
        CREATE SEQUENCE sequence_block_ids;
        ALTER TABLE sequences ADD COLUMN sequence_key bigint GENERATED BY DEFAULT AS IDENTITY UNIQUE,
            ADD COLUMN tail_key bigint NOT NULL UNIQUE DEFAULT nextval('sequence_block_ids');
        CREATE OR REPLACE FUNCTION pg_temp.payload_key_for(ref text) RETURNS bigint STABLE LANGUAGE sql
            AS 'SELECT payload_key FROM payloads WHERE payload_ref=$1';
        CREATE OR REPLACE FUNCTION pg_temp.override_for(ref text, mime text) RETURNS text STABLE LANGUAGE sql
            AS 'SELECT nullif($2,content_type) FROM payloads WHERE payload_ref=$1';
    """)
    drop_reference(c, 'segments', 'content_ref')
    c.executescript("""
        ALTER TABLE segments ADD COLUMN segment_key bigint GENERATED BY DEFAULT AS IDENTITY UNIQUE,
            ADD COLUMN compressed_source_keys bigint[] CHECK (compressed_source_keys IS NULL OR segment_type='compaction'),
            ALTER COLUMN content_ref TYPE bigint USING pg_temp.payload_key_for(content_ref),
            DROP COLUMN content_sha256,
            ALTER COLUMN content_type DROP NOT NULL,
            ALTER COLUMN content_type TYPE text USING pg_temp.override_for(content_ref,content_type);
        ALTER TABLE segments RENAME COLUMN content_ref TO payload_key;
        ALTER TABLE segments RENAME COLUMN content_type TO type_override;
        ALTER TABLE segments ADD FOREIGN KEY(payload_key) REFERENCES payloads(payload_key);
        ANALYZE segments;
        ANALYZE sequences;
    """)
    c.executescript(compact_keys.KEY_FUNCTIONS)
    c.executescript("""
        UPDATE segments t SET compressed_source_keys=ARRAY(
            SELECT s.segment_key FROM unnest(t.compressed_source_ids) WITH ORDINALITY v(id,pos)
            JOIN segments s ON s.segment_id=v.id ORDER BY v.pos
        ) WHERE t.compressed_source_ids IS NOT NULL;
    """)
    if c.execute("""
        SELECT 1 FROM segments WHERE cardinality(compressed_source_ids)
            IS DISTINCT FROM cardinality(compressed_source_keys) LIMIT 1
    """).fetchone() is not None:
        raise ValueError("Compaction references a missing Segment")
    c.execute("ALTER TABLE segments DROP COLUMN compressed_source_ids")
    for col in ['source_segment_id', 'target_segment_id']:
        drop_reference(c, 'segment_relations', col)
    c.executescript("""
        ALTER TABLE segment_relations
          ALTER COLUMN source_segment_id TYPE bigint USING segment_key_of(source_segment_id),
          ALTER COLUMN target_segment_id TYPE bigint USING segment_key_of(target_segment_id);
        ALTER TABLE segment_relations RENAME COLUMN source_segment_id TO source_segment_key;
        ALTER TABLE segment_relations RENAME COLUMN target_segment_id TO target_segment_key;
        ALTER TABLE segment_relations
          ADD FOREIGN KEY(source_segment_key) REFERENCES segments(segment_key),
          ADD FOREIGN KEY(target_segment_key) REFERENCES segments(segment_key);
        ALTER TABLE chat_message_positions
          ALTER COLUMN sequence_id TYPE bigint USING sequence_key_of(sequence_id),
          ALTER COLUMN source_id TYPE bytea USING position_key(source_id);
        ALTER TABLE chat_message_positions RENAME COLUMN sequence_id TO sequence_key;
        ALTER TABLE chat_message_positions RENAME COLUMN source_id TO source_key;
        ALTER TABLE chat_message_positions ADD FOREIGN KEY(sequence_key) REFERENCES sequences(sequence_key);
        ALTER TABLE sequence_segments RENAME TO sequence_segments_before_rewrite;
    """)
    c.execute(compact_keys.RELATION_VIEW)
    c.execute(POSITION_VIEW)
    drop_reference(c, 'agents', 'trace_sequence_id')
    drop_reference(c, 'operation_positions', 'sequence_id')
    c.executescript("""
        ALTER TABLE agents ALTER COLUMN trace_sequence_id TYPE bigint USING sequence_key_of(trace_sequence_id);
        ALTER TABLE agents RENAME COLUMN trace_sequence_id TO trace_sequence_key;
        ALTER TABLE agents ADD FOREIGN KEY(trace_sequence_key) REFERENCES sequences(sequence_key);
        ALTER TABLE operation_positions ALTER COLUMN sequence_id TYPE bigint USING sequence_key_of(sequence_id);
        ALTER TABLE operation_positions RENAME COLUMN sequence_id TO sequence_key;
        ALTER TABLE operation_positions ADD FOREIGN KEY(sequence_key) REFERENCES sequences(sequence_key);
        ALTER TABLE chat_actor_activity ALTER COLUMN sequence_id TYPE bigint USING sequence_key_of(sequence_id);
        ALTER TABLE chat_actor_activity RENAME COLUMN sequence_id TO sequence_key;
        ALTER TABLE chat_actor_activity ADD FOREIGN KEY(sequence_key) REFERENCES sequences(sequence_key);
    """)
    c.executescript(compact_keys.TRACE_REFERENCE_VIEWS)
    c.executescript(sequence_storage.DDL)
    c.executescript("""
        CREATE TEMP TABLE original_members ON COMMIT DROP AS
            SELECT s.tail_key AS block_key,s.sequence_key,m.ordinal,g.segment_key
            FROM sequence_segments_before_rewrite m JOIN sequences s USING(sequence_id) JOIN segments g USING(segment_id);
        ANALYZE pg_temp.original_members;
    """)
    share_historical_ranges(c)
    c.executescript("ANALYZE sequence_members; ANALYZE sequence_prefixes; ANALYZE chat_message_positions; ANALYZE segment_relations;")
    # A count alone cannot detect a changed ordinal or a duplicated inherited
    # occurrence. EXCEPT ALL covers each tuple, including its multiplicity.
    check = c.execute("""
        SELECT (SELECT count(*) FROM sequence_member_keys) AS resolved,
          EXISTS (SELECT sequence_key,ordinal,segment_key FROM pg_temp.original_members
                  EXCEPT ALL SELECT sequence_key,ordinal,segment_key FROM sequence_member_keys) AS missing,
          (SELECT count(*) FROM segments WHERE type_override IS NOT NULL) AS type_exceptions
    """).fetchone()
    if check['missing'] or check['resolved'] != before['logical_members'] or check['type_exceptions'] != before['type_exceptions']:
        raise ValueError(f"AgentData rewrite verification failed: {dict(check)}; before={before}")
    c.execute("DROP TABLE sequence_segments_before_rewrite")
    c.execute("UPDATE agent_store_meta SET value=%s WHERE key='schema'", (AGENT_DATA_SCHEMA,))
    return {'changed': True, **before, 'physical_members': c.execute(
        "SELECT count(*) AS n FROM sequence_members").fetchone()['n']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    db = portal_database(schema='agent')
    if args.apply:
        with db.transaction() as c:
            report = migrate(c)
    else:
        with db.readonly_snapshot() as c:
            state = storage_state(c)
            report = {'state': state, **(legacy_counts(c) if state == 'legacy' else {})}
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
