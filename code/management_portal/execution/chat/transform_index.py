"""Reachable source messages of a transformed Segment, shared by all its occurrences."""
KINDS = "('message.group','provider_input.compose','provider_input.append','agent_harness.prepare_invocation')"

TABLE = """
CREATE TABLE chat_transform_sources (
    message_id text NOT NULL,
    target_segment_key bigint NOT NULL REFERENCES segments(segment_key) ON DELETE CASCADE,
    PRIMARY KEY (message_id,target_segment_key)
);
CREATE INDEX chat_transform_sources_target_idx ON chat_transform_sources(target_segment_key);
"""

BACKFILL = f"""
WITH RECURSIVE ancestors(message_id,target_segment_key) AS (
    SELECT s.metadata_json#>>'{{message,message_id}}', r.target_segment_key
    FROM segment_relations r JOIN segments s ON s.segment_key=r.source_segment_key
    WHERE r.operation_type IN {KINDS} AND s.metadata_json#>>'{{message,message_id}}' IS NOT NULL
    UNION SELECT a.message_id,r.target_segment_key FROM ancestors a JOIN segment_relations r
        ON r.source_segment_key=a.target_segment_key WHERE r.operation_type IN {KINDS}
) INSERT INTO chat_transform_sources SELECT * FROM ancestors ON CONFLICT DO NOTHING
"""

# A new edge affects its source and every reachable target. A concurrent
# extension must lock its source, so the checked closure stays fixed through commit.
TARGETS = f"""
WITH RECURSIVE targets(segment_key) AS (
        SELECT NEW.target_segment_key UNION
        SELECT r.target_segment_key FROM targets t JOIN segment_relations r ON r.source_segment_key=t.segment_key
        WHERE r.operation_type IN {KINDS}
    )
"""

TRANSFORM_FUNCTION = f"""
CREATE OR REPLACE FUNCTION add_chat_transform_sources() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE target_keys bigint[];
BEGIN
    {TARGETS} SELECT ARRAY(SELECT segment_key FROM targets)
        INTO target_keys;
    PERFORM segment_key FROM segments WHERE segment_key=ANY(target_keys) OR segment_key=NEW.source_segment_key
        ORDER BY segment_key FOR NO KEY UPDATE;
    IF EXISTS ({TARGETS} SELECT FROM targets WHERE NOT (segment_key=ANY(target_keys))) THEN
        RAISE EXCEPTION 'Concurrent change to chat transform descendants' USING ERRCODE='40001';
    END IF;
    WITH sources(message_id) AS (
        SELECT metadata_json#>>'{{message,message_id}}' FROM segments WHERE segment_key=NEW.source_segment_key
        UNION SELECT message_id FROM chat_transform_sources WHERE target_segment_key=NEW.source_segment_key
    )
    INSERT INTO chat_transform_sources SELECT message_id,segment_key FROM sources CROSS JOIN unnest(target_keys) AS targets(segment_key)
        WHERE message_id IS NOT NULL ON CONFLICT DO NOTHING;
    RETURN NEW;
END $$;
"""

TRIGGER = TRANSFORM_FUNCTION + f"""
CREATE TRIGGER add_chat_transform_sources AFTER INSERT ON segment_relations
FOR EACH ROW WHEN (NEW.operation_type IN {KINDS}) EXECUTE FUNCTION add_chat_transform_sources();
"""

# Restoring selected history derives only from the edges and identities
# actually present in the archive. Physical Segment keys are target-local.
BACKFILL_FUNCTION = """
CREATE FUNCTION backfill_chat_transform_sources() RETURNS void
LANGUAGE sql SET search_path FROM CURRENT AS $body$
""" + BACKFILL + """
$body$;
"""
