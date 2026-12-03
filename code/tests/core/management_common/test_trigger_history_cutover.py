"""Rehearse the offline migration on a private database of the pytest cluster."""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from scripts import migrate_trigger_path_history as migration


@pytest.fixture
def db():
    dsn = os.environ["PORTAL_POSTGRES_TEST_DSN"]
    name = "cutover_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            with psycopg.connect(dsn, dbname=name, autocommit=True, row_factory=dict_row) as conn:
                conn.execute("""
                CREATE SCHEMA society;
                CREATE SCHEMA agent;
                SET search_path TO society;
                CREATE TABLE trigger_paths(trigger_path_id text PRIMARY KEY,lineage_id text,
                  input_json jsonb DEFAULT '{}',occurred_at timestamptz DEFAULT now(),revision int DEFAULT 1,status text,finished_at timestamptz);
                CREATE TABLE trigger_path_steps(step_id text PRIMARY KEY,trigger_path_id text REFERENCES trigger_paths,
                  node_id text,kind text,activation_key text,input_message_id text,status text,
                  created_at timestamptz,started_at timestamptz,finished_at timestamptz,
                  checkpoint_json jsonb DEFAULT '{}',result_json jsonb DEFAULT '{}');
                CREATE TABLE trigger_path_step_edges(trigger_path_id text,source_step_id text REFERENCES trigger_path_steps,
                  target_step_id text REFERENCES trigger_path_steps,wire_id text);
                CREATE TABLE trigger_path_execution_links(step_id text REFERENCES trigger_path_steps,execution_id text);
                CREATE TABLE conversation_input_states(resident_id text,message_id text,state text,updated_at timestamptz);
                CREATE TABLE agent.executions(execution_id text,agent_id text,started_at timestamptz);
                CREATE TABLE agent.execution_inputs(message_id text,execution_id text);
                CREATE TABLE pending_event_deliveries(lineage_id text,wire_id text,delivery_json jsonb);
                CREATE TABLE lineage_nodes(lineage_id text,node_id text,node_type text,deleted_at timestamptz);
                CREATE TABLE lineage_edges(lineage_id text,config_json jsonb,deleted_at timestamptz);
                CREATE TABLE component_work(lineage_id text,operator_id text,checkpoint_json jsonb,PRIMARY KEY(lineage_id,operator_id));
                CREATE TABLE effect_work(lineage_id text,activation_key text,checkpoint_json jsonb);
                """)
                yield conn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def test_rehearse_and_resume(db):
    db.execute("""INSERT INTO trigger_paths(trigger_path_id,lineage_id,status,finished_at)
        VALUES ('a','l','completed','2026-11-01'),('b','l','active',NULL),('c','l','active',NULL);
        INSERT INTO trigger_path_steps(step_id,trigger_path_id,node_id,kind,activation_key,input_message_id,status,
          created_at,finished_at) VALUES
          ('a0','a','src','event','event',NULL,'completed','2026-10-01','2026-10-02'),
          ('a1','a','r','resident','m','m','completed','2026-10-01','2026-10-02'),
          ('a2','a','wire','operator','cur',NULL,'completed','2026-10-01','2026-10-02'),
          ('a3','a','fx','effect','k',NULL,'completed','2026-10-02','2026-10-03'),
          ('b0','b','src','event','ev',NULL,'completed','2026-10-01','2026-10-02'),
          ('b1','b','r','resident','queued','queued','completed','2026-10-01','2026-10-02'),
          ('b2','b','w','operator','cur',NULL,'waiting','2026-10-01',NULL),
          ('b3','b','fx','effect','manual',NULL,'running','2026-10-01',NULL),
          ('c1','c','fx','effect','orphan',NULL,'running','2026-10-01',NULL);
        INSERT INTO lineage_nodes VALUES ('l','fx','effect',NULL);
        INSERT INTO lineage_edges VALUES ('l','{"traversal_group":"fx"}',NULL),
          ('l','{"traversal_group":"fractional"}',NULL);
        INSERT INTO component_work VALUES ('l','fx','{"paused":true}');
        UPDATE trigger_paths SET input_json='{"payload":{"trigger_traversals":{"fx":4,"fractional":1.5}}}' WHERE trigger_path_id='a';
        INSERT INTO trigger_path_step_edges VALUES ('a','a0','a1','rw'),('a','a0','a2','wire'),
          ('a','a0','a3','wire'),('b','b0','b2','w');
        INSERT INTO agent.executions VALUES ('exec','r','2026-10-02');
        INSERT INTO agent.execution_inputs VALUES ('m','exec');
        INSERT INTO conversation_input_states VALUES ('r','m','failed','2026-11-01'),('r','queued','running','2026-10-02');
        INSERT INTO pending_event_deliveries VALUES ('l','w',
          '{"cursor":"cur","event":{"id":"ev","payload":{"trigger_path_id":"b"}},"queued_at":"2026-10-01"}');
        INSERT INTO effect_work VALUES ('l','manual','{"calls":{"c1":{"status":"unresolved"}}}');
        UPDATE trigger_path_steps SET result_json='{"error":"dispatch"}' WHERE step_id='a0';
        """)
    calls = {k: {"position": k, "sequence": seq, "caller": caller, "index": seq, "business_ids": {}}
             for k, seq, caller in [("c2", 8, "two"), ("c1", 2, "one")]}
    db.execute("UPDATE trigger_path_steps SET result_json=%s WHERE step_id='a3'", (Jsonb({"calls": calls}),))
    assert migration.migrate(db) == [{"old": "completed", "new": "failed", "rows": 1}]
    assert db.execute("SELECT to_regclass('trigger_path_work') t").fetchone()["t"] is None
    with db.transaction():
        migration.initialize(db)
        assert migration.migrate_page(db, 1)
    assert migration.migrate(db, apply=True, batch=1) == []
    assert migration.migrate(db, apply=True) == []
    paths = {r["trigger_path_id"]: r for r in db.execute("SELECT * FROM trigger_paths")}
    assert paths["a"]["status"] == "failed" and paths["a"]["result_json"] == {"error": "dispatch", "dispatch_failed": False}
    assert paths["c"]["status"] == "cancelled"
    assert paths["b"]["status"] == "active"
    checkpoint = db.execute("SELECT checkpoint_json FROM component_work WHERE operator_id='fx'").fetchone()["checkpoint_json"]
    assert not db.execute("SELECT 1 FROM component_work WHERE operator_id='fractional'").fetchone()
    assert checkpoint["paused"] and checkpoint["traversal_count"] == 4
    assert checkpoint["latest_effect"]["step_id"] == "c1" and checkpoint["latest_effect"]["status"] == "cancelled"
    steps = {r["step_id"]: r for r in db.execute("SELECT * FROM trigger_path_steps")}
    assert set(steps) == {"a1", "a3", "b1", "b3", "c1"}
    assert steps["a3"]["created_at"].day == 1 and steps["a3"]["wire_id"] == "wire"
    assert steps["a1"]["started_at"].day == 2 and steps["a1"]["status"] == "failed"
    assert steps["a3"]["result_json"] == {"caller": "one", "calls": [
        {"position": "c1", "sequence": 2}, {"position": "c2", "sequence": 8, "caller": "two"}]}
    work = db.execute("SELECT checkpoint_json FROM trigger_path_work").fetchone()["checkpoint_json"]
    assert work["steps"]["b1"]["status"] == "running" and "b3" in work["steps"]
    assert work["deliveries"]["b2"] == {
        "step_id": "b2", "event_id": "ev", "wire_id": "w", "cursor": "cur", "queued_at": "2026-10-01"}
    assert work["outbox"] == {}


def test_conflicting_predecessors_roll_back_page(db):
    db.execute("""INSERT INTO trigger_paths(trigger_path_id,lineage_id,status) VALUES ('p','l','active');
        INSERT INTO trigger_path_steps(step_id,trigger_path_id,node_id,kind,activation_key,status,created_at)
        VALUES ('src','p','src','event','e','pending',now()), ('x','p','x','effect','x','running',now()),
               ('y','p','y','effect','y','running',now());
        INSERT INTO trigger_path_step_edges VALUES ('p','src','y','a'),('p','x','y','b')""")
    with pytest.raises(ValueError, match="Multiple predecessors"):
        migration.migrate(db, apply=True)
    assert db.execute("SELECT after_id FROM ef77_cutover_progress").fetchone()["after_id"] == ""
    assert db.execute("SELECT count(*) n FROM trigger_path_step_edges").fetchone()["n"] == 2


def test_active_input_failure_and_ambiguous_wire_history(db):
    db.execute("""INSERT INTO trigger_paths(trigger_path_id,lineage_id,status,finished_at)
          VALUES ('f','l','active',NULL),('many','l','completed',now());
        INSERT INTO trigger_path_steps(step_id,trigger_path_id,node_id,kind,activation_key,input_message_id,
          status,created_at,finished_at) VALUES
          ('r','f','resident','resident','m','m','pending',now(),NULL),
          ('root','many','src','event','e',NULL,'completed',now(),now()),
          ('d1','many','w','operator','d1',NULL,'completed',now(),now()),
          ('d2','many','w','operator','d2',NULL,'completed',now(),now()),
          ('t1','many','fx','effect','fx',NULL,'completed',now(),now());
        INSERT INTO trigger_path_step_edges VALUES ('many','root','d1','w'),('many','root','d2','w'),
          ('many','root','t1','w');
        INSERT INTO conversation_input_states VALUES ('resident','m','failed',now())""")
    migration.migrate(db, apply=True)
    failed = db.execute("SELECT p.status,w.checkpoint_json AS work FROM trigger_path_work w "
                        "JOIN trigger_paths p USING(trigger_path_id)").fetchone()
    assert failed["status"] == "failed"
    assert failed["work"]["closed"] and failed["work"]["outbox"] == {"failed_path": {"kind": "failed_path"}}
    assert {s["step_id"] for s in db.execute("SELECT step_id FROM trigger_path_steps WHERE trigger_path_id='many'")} == {
        "d1", "d2", "t1"}
