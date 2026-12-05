"""Online PostgreSQL indexes for references to Harness artifacts."""
from __future__ import annotations

from contextlib import contextmanager

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from ..agent_data.artifacts import TEXT_FIELDS


# These immutable functions are part of the index definition. An extraction
# change needs new function/index names so a running query cannot use old keys.
# SQL-standard RETURN bodies bind the overloads at install time. Index updates
# also run from sessions with a different search_path (for example TRUNCATE).
FUNCTIONS = (
    """CREATE OR REPLACE FUNCTION harness_artifact_handles(value text) RETURNS text[]
       LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
       RETURN CASE WHEN strpos(value, 'ha1_') > 0 THEN ARRAY(
           SELECT match[1] FROM regexp_matches(
               value COLLATE "C", '(ha1_[0-9a-f]{64})', 'g'
           ) AS match
       ) ELSE ARRAY[]::text[] END""",
    r"""CREATE OR REPLACE FUNCTION harness_artifact_handles(value bytea) RETURNS text[]
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
        RETURN CASE WHEN position('ha1_'::bytea in value) > 0 THEN
            harness_artifact_handles(encode(value, 'escape'))
        ELSE ARRAY[]::text[] END""",
    """CREATE OR REPLACE FUNCTION harness_artifact_handles(value jsonb) RETURNS text[]
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
        RETURN harness_artifact_handles(value::text)""",
)

# Every original record field is still a retention root after decomposition.
ARTIFACT_HANDLES = " || ".join(
    f"harness_artifact_handles({column})"
    for column in ("content", "metadata", "extra", "chat_display", "operation_id", "agent_id", "created_at_text", *TEXT_FIELDS)
)

INDEXES = (
    ("payloads_harness_handles_gin", "payloads", "gin (harness_artifact_handles(body))"),
    ("compaction_items_harness_handles_gin", "compaction_items", "gin (harness_artifact_handles(body))"),
    ("operations_harness_handles_gin", "agent_operations", "gin (harness_artifact_handles(data_json))"),
    ("artifacts_harness_handles_gin", "agent_artifacts", f"gin (({ARTIFACT_HANDLES}))"),
    ("display_harness_handles_gin", "segments", "gin (harness_artifact_handles(chat_display)) WHERE chat_display IS NOT NULL"),
    ("segments_harness_content_ref_idx", "segments", "btree (payload_key)"),
)


def _reference_exists(matches: str) -> str:
    return f"""EXISTS (
        SELECT FROM agent_operations
        WHERE harness_artifact_handles(data_json) {matches}
    ) OR EXISTS (
        SELECT FROM agent_artifacts
        WHERE ({ARTIFACT_HANDLES}) {matches}
    ) OR EXISTS (
        SELECT FROM segments WHERE chat_display IS NOT NULL
        AND harness_artifact_handles(chat_display) {matches}
    ) OR EXISTS (
        SELECT FROM payloads p JOIN LATERAL (
            SELECT FROM segments WHERE payload_key=p.payload_key LIMIT 1
        ) owner ON TRUE
        WHERE harness_artifact_handles(p.body) {matches}
    ) OR EXISTS (
        SELECT FROM compaction_items i JOIN LATERAL (
            SELECT FROM compaction_parts m JOIN segments s USING(payload_key)
            WHERE m.item_key=i.item_key LIMIT 1
        ) owner ON TRUE
        WHERE harness_artifact_handles(i.body) {matches}
    )"""


# Most expired orphan batches have no match at all. Probe each index once
# with the whole batch. Only a positive probe needs per-handle ownership.
BATCH_REFERENCE_QUERY = (
    "SELECT " + _reference_exists("&& input.handles") + " AS present "
    "FROM (SELECT %s::text[] AS handles) input"
)
REFERENCE_QUERY = (
    "SELECT candidate.handle FROM unnest(%s::text[]) AS candidate(handle) WHERE "
    + _reference_exists("@> ARRAY[candidate.handle]")
)


@contextmanager
def reference_session(database):
    """Use an independent session for concurrent DDL or a short cleanup transaction."""
    with psycopg.connect(database.dsn, autocommit=True, row_factory=dict_row) as connection:
        connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(database.schema)))
        yield connection


def install_reference_functions(connection) -> None:
    for statement in FUNCTIONS:
        connection.execute(statement)


def index_states(connection) -> dict[tuple[str, str], bool]:
    return {
        (row["name"], row["table"]): row["valid"]
        for row in connection.execute("""
            SELECT c.relname AS name, t.relname AS "table", (i.indisvalid AND i.indisready AND i.indislive) AS valid
            FROM pg_catalog.pg_index i
            JOIN pg_catalog.pg_class c ON c.oid = i.indexrelid
            JOIN pg_catalog.pg_class t ON t.oid = i.indrelid
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema() AND c.relname = ANY(%s)
              AND t.relnamespace = c.relnamespace AND t.relname = ANY(%s)
        """, ([name for name, _, _ in INDEXES], [table for _, table, _ in INDEXES]))
    }


def build_indexes(database) -> None:
    """Build online; an interrupted concurrent build is removed and rebuilt."""
    with database.read() as session:
        key = session.execute("SELECT hashtextextended(current_schema() || ':harness-index-install',0)").fetchone()[0]
    with database.advisory_lock(key, yield_session=True) as locked:
        connection = locked.cursor(row_factory=dict_row)
        connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(database.schema)))
        existing = index_states(connection)
        for name, table, expression in INDEXES:
            if existing.get((name, table)):
                continue
            if (name, table) in existing:
                connection.execute(sql.SQL("DROP INDEX CONCURRENTLY {}").format(sql.Identifier(name)))
            connection.execute(sql.SQL("CREATE INDEX CONCURRENTLY {} ON {} USING {}").format(
                sql.Identifier(name), sql.Identifier(table), sql.SQL(expression),
            ))
        if not indexes_valid(connection):
            raise RuntimeError("Harness reference indexes did not become valid")


def indexes_valid(connection) -> bool:
    states = index_states(connection)
    return all(states.get((name, table), False) for name, table, _ in INDEXES)


class ReferenceIndexesUnavailable(RuntimeError):
    pass


LOOKUP_TIMEOUT_MS = 30_000
RECHECK_TIMEOUT_MS = 200


def lookup_references(connection, handles, *, timeout_ms):
    connection.execute("SELECT set_config('statement_timeout', %s, true)", (str(timeout_ms),))
    connection.execute("SET LOCAL enable_seqscan = off")
    connection.execute("SET LOCAL jit = off")
    if not connection.execute(BATCH_REFERENCE_QUERY, (handles,)).fetchone()["present"]:
        return set()
    return {row["handle"] for row in connection.execute(REFERENCE_QUERY, (handles,))}


@contextmanager
def check_references(connection, handles: list[str]):
    """Final writer fence for confirmed candidates, held through physical unlink."""
    with connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        # Direct SQL can insert a handle or attach an existing payload. A
        # file/advisory lock alone cannot fence those writers. Never queue
        # behind them, and acquire this barrier only for a negative batch.
        connection.execute("LOCK TABLE payloads, compaction_parts, compaction_items, "
                           "agent_operations, agent_artifacts, segments IN SHARE MODE NOWAIT")
        if not indexes_valid(connection):
            raise ReferenceIndexesUnavailable
        yield lookup_references(connection, handles, timeout_ms=RECHECK_TIMEOUT_MS)
