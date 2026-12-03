"""Off-trace storage preserves the records and positions used by Chat.

:module: platform.core
"""
import os
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.postgres.database import PostgresConnection
from management_portal.execution.agent_data.artifacts import put_artifact
from scripts.migrations.migrate_agent_artifacts import migrate


@pytest.fixture
def isolated_schema():
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=dict_row) as db:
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
    migrate(c)
    migrate(c)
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


def test_migrate_legacy_overlay_transaction(isolated_schema):
    """孤立收据阻止提交；修复归属后保留异常正文、空值、旧附件和事件，并可重跑。"""
    c = isolated_schema
    c.executescript("""
        CREATE TABLE agent_operations(operation_id text PRIMARY KEY,kind text,agent_id text,
            session_ref text DEFAULT '',created_at timestamptz DEFAULT now(),data_json jsonb);
        CREATE TABLE operation_positions(sequence_id text, operation_id text REFERENCES agent_operations(operation_id),
            ordinal bigint,PRIMARY KEY(sequence_id,operation_id));
        CREATE TABLE segments(segment_id text PRIMARY KEY,metadata_json jsonb,content_type text,
            created_by_agent_id text,content_ref text);
        CREATE TABLE payloads(payload_ref text PRIMARY KEY,body bytea);
        INSERT INTO segments SELECT k,'{"message":{"role":"agent"}}','text/plain','A','body'
            FROM unnest(ARRAY['equal','different']) k;
        INSERT INTO payloads VALUES ('body','canonical');
    """)
    def record(identity, kind, data):
        c.execute("INSERT INTO agent_operations(operation_id,kind,agent_id,data_json) VALUES(%s,%s,'A',%s)",
                  (identity, kind, Jsonb(data)))

    parts = [{"type":"text","text":"canonical"}]
    record("message_artifact:equal", "message_artifact", {"content_parts":parts, "origin":"X", "usage":{"n":2}})
    exceptional = {"content_parts": [{"type":"text","text":"override"}],"provider_response":{"attachments":[1]}}
    record("message_artifact:different","message_artifact",exceptional)
    record("message_artifact:absent","message_artifact",{})
    historical = {"execution_id":None,"segment_id":"alias","created_by_agent_id":"A","metadata":None,"other":{"k":None}}
    record("notice","notice",historical)
    record("history","artifact",{"metadata":{"kind":"fork_history_delivery"}})
    record("reset","context_reset",{"boundary":1})
    c.execute("INSERT INTO operation_positions VALUES ('seq','notice',1),('seq','reset',2),('seq','history',3)")
    with pytest.raises(ValueError, match="Unresolved message artifact"), c.raw.transaction():
        migrate(c)
    assert not c.execute("SELECT to_regclass('agent_artifacts') AS row").fetchone()["row"]
    c.execute("DELETE FROM agent_operations WHERE operation_id='message_artifact:absent'")
    migrate(c)
    migrate(c)
    displays = {row["segment_id"]:row["chat_display"] for row in c.execute("SELECT * FROM segments")}
    assert displays == {"equal":{"origin":"X","usage":{"n":2}}, "different":exceptional}
    assert c.execute("SELECT data_json FROM agent_artifact_records WHERE operation_id='notice'").fetchone()["data_json"] == historical
    assert [row["operation_id"] for row in c.execute("SELECT operation_id FROM agent_operations")] == ["reset"]
    rows = c.execute("SELECT event_ref,artifact_ref FROM operation_positions ORDER BY ordinal").fetchall()
    assert rows == [{"event_ref":None,"artifact_ref":"notice"}, {"event_ref":"reset","artifact_ref":None},
                    {"event_ref":None,"artifact_ref":"history"}]
