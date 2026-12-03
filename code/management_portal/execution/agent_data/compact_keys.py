"""Statement-level conversions at the public-ID boundary.

Chat positions can point at Segments, notices, or a sync mark. The discriminator
preserves arbitrary historical strings and removes the common hex/text overhead.
"""

KEY_FUNCTIONS = """
CREATE FUNCTION segment_key_of(id text) RETURNS bigint LANGUAGE sql STABLE STRICT
AS 'SELECT segment_key FROM segments WHERE segment_id=$1';
CREATE FUNCTION sequence_key_of(id text) RETURNS bigint LANGUAGE sql STABLE STRICT
AS 'SELECT sequence_key FROM sequences WHERE sequence_id=$1';
CREATE FUNCTION position_key(id text) RETURNS bytea LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT CASE WHEN octet_length(id)=40 AND id COLLATE "C" ~ '^segment_[0-9a-f]{32}$'
          THEN decode('01' || substring(id from 9),'hex')
          ELSE decode('00','hex') || convert_to(id,'UTF8') END $$;
CREATE FUNCTION position_id(key bytea) RETURNS text LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$ SELECT CASE get_byte(key,0) WHEN 1 THEN 'segment_' || encode(substring(key from 2),'hex')
          ELSE convert_from(substring(key from 2),'UTF8') END $$;
"""

RELATION_VIEW = """
CREATE VIEW segment_relation_ids AS
    SELECT r.*, src.segment_id AS source_segment_id, dst.segment_id AS target_segment_id
    FROM segment_relations r
    JOIN segments src ON src.segment_key=r.source_segment_key
    JOIN segments dst ON dst.segment_key=r.target_segment_key
"""

TRACE_REFERENCE_VIEWS = """
CREATE VIEW agent_trace_ids AS
    SELECT a.agent_id, s.sequence_id AS trace_sequence_id, a.updated_at, a.sequence_kind, a.parent_agent_id
    FROM agents a JOIN sequences s ON s.sequence_key=a.trace_sequence_key;
CREATE VIEW positioned_operations AS
    SELECT s.sequence_id, p.* FROM operation_positions p JOIN sequences s USING(sequence_key);
CREATE VIEW trace_actor_activity AS
    SELECT s.sequence_id,a.actor,a.latest_at FROM chat_actor_activity a JOIN sequences s USING(sequence_key);
"""
