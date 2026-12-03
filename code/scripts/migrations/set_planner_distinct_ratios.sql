-- Apply with psql -X -f in autocommit mode so each table lock is released before sampling.
\set ON_ERROR_STOP on
SET lock_timeout = '2s';
SET statement_timeout = '45s';

ALTER TABLE society.conversation_events ALTER COLUMN subject_id SET (n_distinct = -0.32);
ALTER TABLE agent.chat_message_positions ALTER COLUMN message_id SET (n_distinct = -0.65);
ALTER TABLE agent.segments ALTER COLUMN payload_key SET (n_distinct = -0.92),
    ALTER COLUMN execution_id SET (n_distinct = -0.028);
ALTER TABLE society.trigger_path_steps ALTER COLUMN trigger_path_id SET (n_distinct = -0.61);

ANALYZE agent.segment_relations;
ANALYZE agent.sequence_members;
ANALYZE society.conversation_events;
ANALYZE agent.chat_message_positions;
ANALYZE agent.segments;
ANALYZE society.trigger_path_steps;

RESET statement_timeout;
RESET lock_timeout;
