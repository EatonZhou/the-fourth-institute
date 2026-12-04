"""Use only pytest's disposable PostgreSQL server, in a dedicated database."""
import os
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

from scripts import migrate_paper_submission_history as migration


@pytest.fixture
def db():
    name = "paper_history_" + uuid4().hex
    url = os.environ["PORTAL_POSTGRES_TEST_DSN"]
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            with psycopg.connect(url, dbname=name, row_factory=dict_row) as conn:
                conn.execute("""
                    CREATE SCHEMA paper; CREATE SCHEMA society; CREATE SCHEMA agent;
                    CREATE TABLE paper.deep_read_jobs(job_id text primary key, status text, step text,
                        progress int, error text, updated_at timestamptz, created_by text, resident_handoff jsonb);
                    CREATE TABLE society.instruction_executions(instruction_id text,request_key text);
                    CREATE TABLE society.trigger_paths(cause_kind text,cause_id text);
                    CREATE TABLE society.conversation_input_states(message_id text);
                    CREATE TABLE agent.chat_message_positions(business_ref text);
                    INSERT INTO paper.deep_read_jobs SELECT id,'running','confirming submission',18,'',
                        now(),'author','{"instruction_id":"i","request_id":"r","idempotency_key":"k"}'
                        FROM unnest(ARRAY['old','additional','new']) id;
                """)
                conn.commit()
                yield conn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def reviewed(db, monkeypatch):
    rows = db.execute(f"SELECT job_id,{migration.FINGERPRINT} AS digest FROM paper.deep_read_jobs j "
                      "WHERE job_id<>'new'").fetchall()
    db.commit()
    monkeypatch.setattr(migration, "REVIEWED", {r["job_id"]: r["digest"] for r in rows})


def test_preview_apply_repeat(db, reviewed):
    preview = migration.migrate(db)
    assert preview["eligible"] == ["additional", "old"] and preview["updated"] == 0
    assert preview["other_active"] == ["new"]
    assert db.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
    db.commit()
    assert migration.migrate(db, True)["updated"] == 2
    db.commit()
    repeat = migration.migrate(db, True)
    assert repeat["already_applied"] == preview["eligible"] and repeat["updated"] == 0
    assert repeat["other_active"] == ["new"]


@pytest.mark.parametrize("change", [
    "UPDATE paper.deep_read_jobs SET created_by='other' WHERE job_id='old'",
    "UPDATE paper.deep_read_jobs SET progress=42 WHERE job_id='old'",
    "UPDATE paper.deep_read_jobs SET resident_handoff=resident_handoff || "
    """'{"_execution_lease":{"expires_at":9999999999}}' WHERE job_id='old'""",
    "INSERT INTO society.instruction_executions(request_key) VALUES ('k')",
    "INSERT INTO society.trigger_paths VALUES ('instruction','i')",
    "INSERT INTO society.conversation_input_states VALUES ('r')",
    "INSERT INTO agent.chat_message_positions VALUES ('paper-deep-read:old')",
])
def test_changed_row_blocks_whole_batch(db, reviewed, change):
    db.execute(change)
    db.commit()
    report = migration.migrate(db, True)
    assert "old" in report["blocked"] and report["updated"] == 0
    assert db.execute("SELECT count(*) AS n FROM paper.deep_read_jobs WHERE status='running'").fetchone()["n"] == 3
