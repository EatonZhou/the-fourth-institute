"""Offline conversion of retained message envelopes and the notice lookup index.

:module: platform.core
"""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
import pytest

from scripts.migrate_trace_projections import migrate


def test_origin_conversion_is_scoped_atomic_and_repeatable():
    schema = "trace_conversion_" + uuid4().hex
    original = {"sender": {"kind": "mailbox", "id": "mailbox"},
                "initiated_by": {"kind": "user", "id": "member"},
                "producer": {"kind": "service", "id": "portal"}, "schema": "tfi.message-origin.v2"}
    body = {"message": {"origin": original, "parts": [{"quoted": original}]}}
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            conn.execute("CREATE TABLE segments(metadata_json jsonb)")
            conn.execute("CREATE TABLE agent_artifacts(metadata jsonb,kind text)")
            conn.execute("CREATE TABLE resident_execution_work(preparation_json jsonb,progress_json jsonb)")
            conn.execute("CREATE TABLE resident_mailbox(message_json jsonb,item_json jsonb)")
            conn.execute("CREATE TABLE conversation_events(payload_json jsonb)")
            conn.execute("INSERT INTO segments VALUES (%s)", (Jsonb(body),))
            conn.execute("INSERT INTO resident_mailbox VALUES (%s,'{}')", (Jsonb({"origin": {
                "schema": "tfi.message-origin.v1", "sender": {"kind": "user", "id": "member"}}}),))
            group = [{"input_message":{"origin":original}}, {"preview":original}]
            conn.execute("INSERT INTO resident_execution_work VALUES (%s,%s)", (
                Jsonb({"mailbox_members":group}), Jsonb({"send_now_inputs":group})))
            conn.execute("ALTER TABLE resident_mailbox ADD CHECK (message_json#>>'{origin,schema}' <> 'tfi.message-origin')")
            before = migrate(conn, schema, schema, False)
            assert sum(before["old_origins_at_start"].values()) == 4
            assert before["index_after"] == "missing"
            with pytest.raises(psycopg.errors.CheckViolation):
                migrate(conn, schema, schema, True)
            assert conn.execute("SELECT metadata_json FROM segments").fetchone()[0] == body
            conn.execute("ALTER TABLE resident_mailbox DROP CONSTRAINT resident_mailbox_message_json_check")
            assert migrate(conn, schema, schema, True)["index_after"] == "ready"
            changed = conn.execute("SELECT metadata_json FROM segments").fetchone()[0]
            assert changed == {"message": {**body["message"], "origin": {**original, "schema": "tfi.message-origin"}}}
            expected = [{"input_message":{"origin":{**original, "schema":"tfi.message-origin"}}}, group[1]]
            assert conn.execute("SELECT preparation_json,progress_json FROM resident_execution_work").fetchone() == (
                {"mailbox_members":expected}, {"send_now_inputs":expected})
            assert sum(migrate(conn, schema, schema, True)["old_origins_at_start"].values()) == 0
        finally:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
