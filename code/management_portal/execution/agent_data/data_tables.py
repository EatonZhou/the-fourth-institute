"""Fresh AgentData schema installation."""
from __future__ import annotations

from typing import Any

from management_common.agent_data_schema import AGENT_DATA_SCHEMA

from .operations import TABLE_SQL
from ..conversation_projection import CHAT_PREDICATE
from ..chat import position_index as chat_position_index; from .. import execution_inputs


SESSION_TURN_INDEX_SQL = (
    "CREATE INDEX executions_session_turn_idx ON executions("
    "provider_session_ref, started_at, execution_id, agent_id, provider_turn_id) "
    "WHERE provider_session_ref IS NOT NULL"
)
# The queries that find messages among the Segments themselves.
CHAT_READ_INDEX_SQL = {
    # Whether a trace member is a Chat message, without reading its row: the
    # projection (chat_position_index) skips a trace's other Segments.
    "segments_chat_idx": (
        "CREATE INDEX segments_chat_idx ON segments(segment_id) "
        f"INCLUDE (segment_type, started_at, finished_at, created_by_actor_ref) WHERE {CHAT_PREDICATE}"
    ),
    # A message by its identity: groups, transformations and repeated finals.
    "segments_message_idx": (
        "CREATE INDEX segments_message_idx ON segments("
        f"(metadata_json #>> '{{message,message_id}}')) WHERE {CHAT_PREDICATE}"
    ),
}
CHAT_STATISTICS_SQL = {
    "segments_chat_stats": (
        "CREATE STATISTICS segments_chat_stats (mcv) ON "
        "(jsonb_typeof(metadata_json -> 'message')), segment_type FROM segments"
    ),
    # PostgreSQL keeps no statistics for the expressions of partial indexes.
    # Without these, a lookup by message ID is estimated at thousands of rows
    # and the grouped-input recursion sizes its UNION for millions.
    "segments_message_stats": (
        "CREATE STATISTICS segments_message_stats ON "
        "(metadata_json #>> '{message,message_id}') FROM segments"
    ),
}


def initialize_agent_data(connection: Any) -> None:
    connection.execute(
        "SELECT pg_advisory_xact_lock("
        "hashtextextended(current_schema() || ':schema-init', 0))"
    )
    # Missing metadata does not identify an empty database. Never attempt to
    # recreate or migrate a partially populated schema during construction.
    if connection.execute(
        "SELECT 1 FROM information_schema.tables WHERE table_schema=current_schema() LIMIT 1"
    ).fetchone() is not None:
        return

    connection.executescript(
        """
            CREATE TABLE agent_store_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE payloads (
                payload_ref TEXT PRIMARY KEY,
                -- payload_ref is "payload_" plus this digest, so its primary key already keeps the digest unique.
                sha256 TEXT NOT NULL,
                byte_length BIGINT NOT NULL,
                content_type TEXT NOT NULL,
                body BYTEA COMPRESSION lz4 NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );

            CREATE TABLE segments (
                segment_id TEXT PRIMARY KEY,
                segment_type TEXT NOT NULL CHECK (
                    segment_type IN ('input','model','tool','compaction','harness')
                ),
                started_at TIMESTAMPTZ,
                finished_at TIMESTAMPTZ,
                status TEXT NOT NULL,
                created_by_actor_ref TEXT NOT NULL,
                performed_by_actor_ref TEXT NOT NULL,
                content_ref TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                content_type TEXT NOT NULL,
                metadata_json JSONB NOT NULL,
                created_by_agent_id TEXT NOT NULL,
                execution_id TEXT NOT NULL,
                FOREIGN KEY (content_ref) REFERENCES payloads(payload_ref)
            );
            ALTER TABLE segments ALTER COLUMN content_ref SET (n_distinct = -0.92),
                ALTER COLUMN execution_id SET (n_distinct = -0.028);
            CREATE INDEX segments_execution_idx
                ON segments(execution_id, finished_at, segment_id)
                WHERE execution_id <> '';
            CREATE TABLE segment_relations (
                relation_id TEXT PRIMARY KEY,
                relation_type TEXT NOT NULL CHECK (
                    relation_type IN (
                        'derived_from','transformed_from','compressed_from',
                        'extracted_from','merged_from'
                    )
                ),
                source_segment_id TEXT NOT NULL,
                target_segment_id TEXT NOT NULL,
                operation_id TEXT NOT NULL,
                operation_type TEXT NOT NULL,
                operation_version TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                actor_ref TEXT NOT NULL,
                metadata_json JSONB NOT NULL,
                UNIQUE(relation_type, source_segment_id, target_segment_id, operation_id),
                FOREIGN KEY (source_segment_id) REFERENCES segments(segment_id),
                FOREIGN KEY (target_segment_id) REFERENCES segments(segment_id)
            );
            ALTER TABLE segment_relations ALTER COLUMN target_segment_id SET (n_distinct = -0.095);
            CREATE INDEX segment_relations_source_idx
                ON segment_relations(source_segment_id, created_at);
            CREATE INDEX segment_relations_target_idx
                ON segment_relations(target_segment_id, created_at);

            CREATE TABLE sequences (
                sequence_id TEXT PRIMARY KEY,
                created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL,
                created_by_actor_ref TEXT NOT NULL,
                updated_by_actor_ref TEXT NOT NULL
            );

            CREATE TABLE sequence_segments (
                sequence_id TEXT NOT NULL,
                ordinal BIGINT NOT NULL CHECK (ordinal > 0),
                segment_id TEXT NOT NULL,
                PRIMARY KEY(sequence_id, ordinal),
                UNIQUE(segment_id, sequence_id),
                FOREIGN KEY (sequence_id) REFERENCES sequences(sequence_id) ON DELETE CASCADE,
                FOREIGN KEY (segment_id) REFERENCES segments(segment_id)
            );

            ALTER TABLE sequence_segments ALTER COLUMN segment_id SET (n_distinct = -0.57);

            CREATE TABLE agents (
                agent_id TEXT PRIMARY KEY,
                trace_sequence_id TEXT NOT NULL UNIQUE,
                updated_at TIMESTAMPTZ NOT NULL,
                sequence_kind TEXT NOT NULL CHECK (sequence_kind IN ('agent_trace','subagent_trace')),
                parent_agent_id TEXT REFERENCES agents(agent_id),
                CHECK (parent_agent_id IS NULL OR parent_agent_id <> agent_id),
                CHECK (sequence_kind = 'subagent_trace' OR parent_agent_id IS NULL),
                FOREIGN KEY (trace_sequence_id) REFERENCES sequences(sequence_id)
            );

            CREATE INDEX agents_parent_idx ON agents(parent_agent_id);

            CREATE TABLE provider_sessions (
                provider_session_ref TEXT PRIMARY KEY,
                provider TEXT NOT NULL,
                backend_route_id TEXT NOT NULL,
                backend_session_id TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL,
                UNIQUE(provider, backend_route_id, backend_session_id)
            );
            CREATE INDEX provider_sessions_lookup_idx
                ON provider_sessions(provider, backend_session_id, updated_at DESC);

            CREATE TABLE provider_bindings (
                binding_id TEXT PRIMARY KEY,
                provider_session_ref TEXT NOT NULL UNIQUE,
                context_fingerprint TEXT NOT NULL,
                context_injected_at TIMESTAMPTZ,
                context_injection_count BIGINT NOT NULL,
                harness_tool_names_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL,
                FOREIGN KEY (provider_session_ref) REFERENCES provider_sessions(provider_session_ref)
            );

            CREATE TABLE executions (
                execution_id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                actor_ref TEXT NOT NULL,
                provider TEXT NOT NULL,
                provider_session_ref TEXT,
                provider_turn_id TEXT NOT NULL,
                started_at TIMESTAMPTZ,
                finished_at TIMESTAMPTZ,
                status TEXT NOT NULL CHECK (
                    status IN ('preparing','queued','running','completed','failed','cancelled')
                ),
                usage_json JSONB NOT NULL,
                final_message_id TEXT,
                created_at TIMESTAMPTZ NOT NULL,
                FOREIGN KEY (provider_session_ref) REFERENCES provider_sessions(provider_session_ref)
            );
            CREATE INDEX executions_agent_time_idx
                ON executions(agent_id, created_at, execution_id);
            -- The few Executions not over yet: Lineage handoffs still pending.
            CREATE INDEX executions_open_idx ON executions(execution_id)
                WHERE status IN ('preparing','queued','running');
            """
    )
    connection.executescript(TABLE_SQL)
    connection.executescript(execution_inputs.DDL)
    chat_position_index.create(connection)
    connection.execute(SESSION_TURN_INDEX_SQL)
    for sql in (*CHAT_READ_INDEX_SQL.values(), *CHAT_STATISTICS_SQL.values()):
        connection.execute(sql)
    connection.execute(
        "INSERT INTO agent_store_meta(key, value) VALUES ('schema', %s)",
        (AGENT_DATA_SCHEMA,),
    )


def install_harness_execution_facts(connection: Any) -> None:
    """Expose the execution identity and status used by Harness in one read-only join."""
    if connection.execute(
        "SELECT to_regclass(current_schema() || '.harness_execution_facts') AS relation"
    ).fetchone()["relation"] is None:
        connection.execute("""
            CREATE VIEW harness_execution_facts AS
            WITH facts AS (SELECT execution_id, actor_ref, agent_id, status FROM executions)
            SELECT execution_id, actor_ref, agent_id, status FROM facts
        """)
    if connection.execute(
        "SELECT to_regclass(current_schema() || '.harness_compaction_events') AS relation"
    ).fetchone()["relation"] is None:
        connection.execute("""
            CREATE VIEW harness_compaction_events AS
            WITH events AS (
                SELECT execution_id, COALESCE(finished_at, started_at) AS occurred_at
                FROM segments WHERE segment_type = 'compaction'
            )
            SELECT execution_id, occurred_at FROM events
        """)
