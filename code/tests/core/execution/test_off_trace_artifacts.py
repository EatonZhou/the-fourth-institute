"""Off-trace storage preserves the records and positions used by Chat.

:module: platform.core
"""
import os
import uuid

import psycopg
import pytest
from psycopg import sql

from management_common.postgres.database import PostgresConnection, _portal_row_factory
from management_portal.execution.agent_data.artifacts import put_artifact
from management_portal.execution.agent_data.data_tables import initialize_agent_data


@pytest.fixture
def isolated_schema():
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=_portal_row_factory) as db:
        # All DDL and rows disappear on rollback, including the schema itself.
        schema = sql.Identifier("artifact_" + uuid.uuid4().hex)
        db.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        db.execute(sql.SQL("SET LOCAL search_path TO {}").format(schema))
        try:
            yield PostgresConnection(db)
        finally:
            db.rollback()


def test_empty_install_and_exact_native_changes(isolated_schema):
    """只有同一作者和执行的原生回合可以还原通知里的相同 diff。"""
    c = isolated_schema
    initialize_agent_data(c)
    part = {"type": "native_turn", "segment_id": "source", "diff": " a\r\n+乙 \n"}
    def write(identity, kind, agent, execution, content, meta):
        put_artifact(c, operation_id=identity, kind=kind, agent_id=agent, created_at="2026-01-01Z",
                     data={"segment_type": "model", "execution_id": execution, "content": content,
                           "metadata": meta, "segment_id": identity, "created_by_agent_id": agent})

    write("source", "artifact", "A", "turn", part, {"kind": "native_turn"})
    for identity, agent, execution, diff, shared in (
        ("exact", "A", "turn", part["diff"], True),
        ("different-ending", "A", "turn", part["diff"].replace("\r\n","\n"), False),
        ("other-agent", "B", "turn", part["diff"], False),
        ("other-execution", "A", "other", part["diff"], False),
    ):
        meta = {"kind": "assistant_message", "message": {"parts": [{"type": "text"}, {**part, "diff": diff}]}}
        for _ in range(2):
            write(identity, "notice", agent, execution, "", meta)
        row = c.execute("""
            SELECT a.native_turn_id,a.metadata,a.extra,r.data_json FROM agent_artifacts a
            JOIN agent_artifact_records r USING(operation_id) WHERE a.operation_id=%s
        """, (identity,)).fetchone()
        assert (row["native_turn_id"] == "source") is shared
        assert ("diff" not in row["metadata"]["message"]["parts"][1]) is shared
        assert row["data_json"]["metadata"] == meta
        assert row["extra"] == {}
