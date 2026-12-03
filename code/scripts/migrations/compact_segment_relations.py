"""Migrate AgentData ancestry and transformation evidence during the coordinated downtime."""
import argparse
import json

from management_common.portal.database import portal_database


def migrate(c):
    """Run in one transaction, before migrating the Segment and operation tables."""
    if c.execute("SELECT to_regclass(current_schema() || '.segment_relations')").fetchone()[0] is None:
        if c.execute("SELECT to_regclass(current_schema() || '.segments')").fetchone()[0] is not None:
            raise ValueError("Segment table exists without its relation table")
        return {"state": "empty"}
    c.execute("LOCK TABLE segments, segment_relations, agent_operations IN ACCESS EXCLUSIVE MODE")
    if not c.execute("""SELECT 1 FROM pg_attribute WHERE attrelid='segment_relations'::regclass
                        AND attname='relation_id' AND NOT attisdropped""").fetchone():
        current_columns = c.execute("""
            SELECT count(*) FROM pg_attribute WHERE NOT attisdropped AND
                ((attrelid='segment_relations'::regclass AND attname='trace_positions')
                 OR (attrelid='segments'::regclass AND attname IN ('compressed_source_keys','compressed_source_ids')))
        """).fetchone()[0]
        if current_columns != 2:
            raise ValueError("Unknown segment_relations schema")
        return {"state": "current"}

    c.execute("""ALTER TABLE segments ADD COLUMN compressed_source_ids text[]
                 CHECK (compressed_source_ids IS NULL OR segment_type='compaction')""")
    if c.execute("""SELECT 1 FROM segment_relations r JOIN segments s ON s.segment_id=r.target_segment_id
                    WHERE r.relation_type='compressed_from' AND
                          (s.segment_type<>'compaction' OR r.operation_id<>s.execution_id
                           OR r.metadata_json<>'{}' OR r.operation_version<>'1'
                           OR r.operation_type<>'provider.compact') LIMIT 1""").fetchone():
        raise ValueError("Compression relation has additional facts that need explicit migration")
    compressed = c.execute("""WITH changed AS (
                 UPDATE segments s SET compressed_source_ids=compact.sources FROM (
                    SELECT target_segment_id, array_agg(source_segment_id ORDER BY source_segment_id) AS sources
                    FROM segment_relations WHERE relation_type='compressed_from' GROUP BY target_segment_id
                 ) compact WHERE s.segment_id=compact.target_segment_id
                 RETURNING cardinality(s.compressed_source_ids) AS edges
                 ) SELECT coalesce(sum(edges),0) FROM changed""").fetchone()[0]

    # Keep the original table object, constraints, privileges and indexes.
    # Only surviving rows go through the rewrite, so neither the old heap nor
    # its indexes retain pages for millions of deleted compression edges.
    c.execute("""CREATE TEMP TABLE migrating_relations ON COMMIT DROP AS
                 SELECT * FROM segment_relations WHERE relation_type <> 'compressed_from'""")
    c.execute("ALTER TABLE pg_temp.migrating_relations DROP COLUMN relation_id, ADD COLUMN trace_positions jsonb")
    # Validation looks up every transformed edge in the temporary heap.
    c.execute("""CREATE INDEX ON pg_temp.migrating_relations
                 (source_segment_id, target_segment_id, operation_id, operation_type)
                 WHERE relation_type='transformed_from'""")
    c.execute("ANALYZE pg_temp.migrating_relations")
    # Backfill one observed source position per edge. Positions in multiple
    # traces can describe the same immutable edge after a fork.
    if c.execute("""SELECT 1 FROM agent_operations WHERE kind='trace_transformation' AND
                    (session_ref<>'' OR jsonb_typeof(data_json->'sources') IS DISTINCT FROM 'array'
                     OR jsonb_array_length(data_json->'sources')=0
                     OR created_at IS DISTINCT FROM (data_json->>'recorded_at')::timestamptz)
                    LIMIT 1""").fetchone():
        raise ValueError("Incomplete trace transformation receipt")
    c.execute("""CREATE TEMP TABLE migrating_trace_positions ON COMMIT DROP AS
                 SELECT o.operation_id AS receipt_id,o.agent_id,
                        o.data_json->>'operation_id' AS operation_id,
                        o.data_json->>'operation_type' AS operation_type,
                        o.data_json->>'target_segment_id' AS target_segment_id,
                        source->>'segment_id' AS source_segment_id,
                        source->>'content_sha256' AS digest,
                        (o.data_json - ARRAY['operation_id','operation_type','target_segment_id','sources','schema'])
                          || jsonb_build_object('source',source - ARRAY['segment_id','content_sha256']) AS position
                 FROM agent_operations o CROSS JOIN LATERAL jsonb_array_elements(o.data_json->'sources') source
                 WHERE kind='trace_transformation'""")
    c.execute("CREATE UNIQUE INDEX ON migrating_trace_positions(receipt_id,source_segment_id)")
    c.execute("ANALYZE migrating_trace_positions")
    if c.execute("""SELECT 1 FROM migrating_trace_positions p
                    LEFT JOIN segments s ON s.segment_id=p.source_segment_id
                    LEFT JOIN pg_temp.migrating_relations r ON r.relation_type='transformed_from'
                      AND (r.source_segment_id,r.target_segment_id,r.operation_id,r.operation_type)
                        =(p.source_segment_id,p.target_segment_id,p.operation_id,p.operation_type)
                    WHERE r.operation_id IS NULL OR substring(s.content_ref FROM 9) IS DISTINCT FROM p.digest
                    LIMIT 1""").fetchone():
        raise ValueError("Transformation source, operation, or content digest does not match")
    c.execute("""WITH by_agent AS (
                    SELECT source_segment_id,target_segment_id,operation_id,agent_id,
                           jsonb_object_agg(receipt_id,position) AS receipts
                    FROM migrating_trace_positions GROUP BY 1,2,3,4
                 ), by_edge AS (
                    SELECT source_segment_id,target_segment_id,operation_id,
                           jsonb_object_agg(agent_id,receipts) AS positions FROM by_agent GROUP BY 1,2,3
                 )
                 UPDATE pg_temp.migrating_relations r SET trace_positions=e.positions FROM by_edge e
                 WHERE r.relation_type='transformed_from' AND (r.source_segment_id,r.target_segment_id,r.operation_id)
                        =(e.source_segment_id,e.target_segment_id,e.operation_id)""")
    receipts = c.execute("DELETE FROM agent_operations WHERE kind='trace_transformation'").rowcount
    tags = c.execute("""UPDATE agent_operations SET data_json=data_json-'schema'
                        WHERE kind IN ('execution_submission','input_accepted','subscription_native_link')
                          AND data_json ? 'schema'""").rowcount
    c.execute("TRUNCATE TABLE segment_relations")
    # Older installs use different constraint names. Only replace the unique
    # constraint on the new key and the old allowed-relation-type check.
    c.executescript("""DO $migration$
                 DECLARE old_constraint record;
                 BEGIN
                     FOR old_constraint IN
                         SELECT conname FROM pg_constraint k
                         WHERE conrelid='segment_relations'::regclass AND
                               ((contype='c' AND strpos(pg_get_constraintdef(k.oid),'compressed_from')>0
                                  AND array_length(conkey,1)=1 AND conkey[1]=(
                                   SELECT attnum FROM pg_attribute WHERE attrelid=k.conrelid AND attname='relation_type'))
                                OR (contype='u' AND ARRAY(
                                    SELECT attname::text FROM unnest(k.conkey) WITH ORDINALITY key(num,pos)
                                    JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=key.num ORDER BY key.pos
                                )=ARRAY['relation_type','source_segment_id','target_segment_id','operation_id']))
                     LOOP
                         EXECUTE format('ALTER TABLE segment_relations DROP CONSTRAINT %I',old_constraint.conname);
                     END LOOP;
                 END $migration$""")
    c.execute("ALTER TABLE segment_relations DROP COLUMN relation_id, ADD COLUMN trace_positions jsonb")
    c.execute("""ALTER TABLE segment_relations ADD PRIMARY KEY(relation_type,source_segment_id,target_segment_id,operation_id),
                 ADD CHECK (relation_type IN ('derived_from','transformed_from','extracted_from','merged_from')),
                 ALTER COLUMN target_segment_id RESET (n_distinct)""")
    # The staging table was copied from this locked table and underwent the
    # same column changes. This also retains any site-specific extra columns.
    c.execute("INSERT INTO segment_relations SELECT * FROM pg_temp.migrating_relations")
    c.execute("""CREATE INDEX segment_relations_trace_agents_idx ON segment_relations
                 USING gin (jsonb_path_query_array(trace_positions, '$.keyvalue().key'))
                WHERE trace_positions IS NOT NULL""")
    c.execute("ANALYZE segment_relations")
    c.execute("ANALYZE segments (compressed_source_ids)")
    return {"state": "migrated", "compressed_edges": compressed, "receipts": receipts, "format_tags": tags}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', required=True, action='store_true', help='Apply in one AgentData transaction')
    parser.parse_args()
    with portal_database(schema='agent').transaction() as connection:
        result = migrate(connection)
    print(json.dumps(result))


if __name__ == '__main__':
    main()
