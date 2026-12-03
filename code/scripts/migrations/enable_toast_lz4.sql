-- Run with psql -X -d <Portal database> -f enable_toast_lz4.sql as cluster administrator.
-- ALTER SYSTEM persists the default in postgresql.auto.conf. Run without -1.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '3s';
ALTER TABLE agent.payloads ALTER COLUMN body SET COMPRESSION lz4;
ALTER TABLE agent.agent_operations ALTER COLUMN data_json SET COMPRESSION lz4;
ALTER TABLE society.conversation_events ALTER COLUMN payload_json SET COMPRESSION lz4;
ALTER TABLE society.instruction_executions ALTER COLUMN references_json SET COMPRESSION lz4;
ALTER TABLE resource_registry.content_changes ALTER COLUMN payload SET COMPRESSION lz4;
COMMIT;

ALTER SYSTEM SET default_toast_compression = 'lz4';
SELECT pg_reload_conf();
