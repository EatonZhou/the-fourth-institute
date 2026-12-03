-- Apply with psql -X -f in autocommit mode so each table lock is released before sampling.
\set ON_ERROR_STOP on
SET lock_timeout = '2s';
SET statement_timeout = '45s';

ALTER TABLE agent.segment_relations ALTER COLUMN target_segment_id SET (n_distinct = -0.095);
ALTER TABLE agent.sequence_segments ALTER COLUMN segment_id SET (n_distinct = -0.57);
ALTER TABLE lineage.conversation_events ALTER COLUMN subject_id SET (n_distinct = -0.32);
ALTER TABLE agent.chat_message_positions ALTER COLUMN message_id SET (n_distinct = -0.65);
ALTER TABLE agent.segments ALTER COLUMN content_ref SET (n_distinct = -0.92),
    ALTER COLUMN execution_id SET (n_distinct = -0.028);
ALTER TABLE lineage.trigger_path_steps ALTER COLUMN trigger_path_id SET (n_distinct = -0.61);

ANALYZE agent.segment_relations;
ANALYZE agent.sequence_segments;
ANALYZE lineage.conversation_events;
ANALYZE agent.chat_message_positions;
ANALYZE agent.segments;
ANALYZE lineage.trigger_path_steps;

RESET statement_timeout;
RESET lock_timeout;
