"""Offline execution layout, verified against isolated real PostgreSQL transactions.

:module: execution.service
"""
import json
import secrets

import pytest

from management_common.runtime_configuration import configuration
from management_common.postgres.database import PostgresDatabase
from scripts.migrations.execution_layout import migrate
from management_portal.execution.agent_data.execution_facts import KINDS


def test_existing_layout_conflict_rollback_replay_and_unowned_preparations():
    schema = "layout_" + secrets.token_hex(6)
    db = PostgresDatabase(configuration().database_url, schema=schema)
    names = dict(agent_schema=schema, runtime_schema=schema + "_r", society_schema=schema + "_s")
    runtime, society = names["runtime_schema"], names["society_schema"]
    try:
        with db.install_schema() as c:
            assert migrate(c, preparation_ids=["abandoned","stalled","still-owned","ack-pending"], **names) == []
            c.execute(f"CREATE SCHEMA {runtime}")
            c.execute(f"CREATE SCHEMA {society}")
            c.execute("""CREATE TABLE executions(execution_id text PRIMARY KEY, agent_id text, provider_session_ref text,
                       started_at timestamptz,finished_at timestamptz,created_at timestamptz,status text,usage_json jsonb)""")
            c.execute("CREATE TABLE execution_inputs(execution_id text,message_id text,PRIMARY KEY(execution_id,message_id))")
            c.execute("""CREATE TABLE agent_operations(operation_id text PRIMARY KEY,kind text,agent_id text,
                       session_ref text,created_at timestamptz,data_json jsonb)""")
            c.execute("CREATE TABLE operation_positions(sequence_id text,ordinal bigint,operation_id text REFERENCES agent_operations)")
            c.execute(f"""CREATE TABLE {runtime}.executions(execution_id text PRIMARY KEY, request_json jsonb,status text,
                       error text,cancel_requested bigint NOT NULL DEFAULT 0,usage_accounted bigint NOT NULL DEFAULT 0)""")
            c.execute(f"CREATE TABLE {runtime}.execution_store_meta(key text PRIMARY KEY,value text)")
            c.execute(f"""CREATE TABLE {runtime}.capacity_settings(capacity_key text PRIMARY KEY,limit_value bigint NOT NULL,
                       updated_at timestamptz NOT NULL,updated_by text NOT NULL)""")
            c.execute(f"CREATE SEQUENCE {society}.resident_execution_revision")
            c.execute(f"CREATE TABLE {society}.resident_execution_work(execution_id text PRIMARY KEY,resident_id text,progress_json jsonb,preparation_json jsonb,revision bigint)")
            c.execute(f"CREATE TABLE {society}.resident_execution_configuration(resident_id text,backend_route_id text,execution_settings_json jsonb)")
            c.execute(f"CREATE TABLE {society}.resident_execution_release_work(execution_id text PRIMARY KEY)")
            c.execute("INSERT INTO executions VALUES('e','r','session',now(),now(),now(),'failed','{}')")
            for identity in ("abandoned","stalled","still-owned","ack-pending"):
                c.execute("INSERT INTO executions VALUES(%s,'r',NULL,NULL,NULL,'2026-11-01','preparing','{}')", (identity,))
            c.execute(f"INSERT INTO {society}.resident_execution_work VALUES ('still-owned')")
            c.execute(f"INSERT INTO {society}.resident_execution_release_work VALUES ('ack-pending')")
            c.execute(f"INSERT INTO {society}.resident_execution_configuration VALUES ('r','','{{}}')")
            c.execute(f"INSERT INTO {society}.resident_execution_work VALUES ('stalled','r',%s,'{{}}',1)",
                      (json.dumps({"updated_at":"2026-11-01T00:00:00Z"}),))
            c.execute("INSERT INTO execution_inputs VALUES ('e','m')")
            c.execute(f"""INSERT INTO {runtime}.executions VALUES ('e',%s,'failed','test failure',1,0)""",
                      (json.dumps({"runtime_options":{"model":"model-fixture","reasoning_effort":"high"}}),))
            for kind in (*KINDS,"input_retry_member"):
                data = {"evidence_execution_id":"e"} if kind == "input_accepted" else {"execution_id":"e"}
                key = kind + ":e"
                if kind == "input_retry_member":
                    key += ":m"
                    data["input_message_id"] = "m"
                c.execute("INSERT INTO agent_operations VALUES (%s,%s,'r','session',now(),%s)", (key,kind,json.dumps(data)))
            c.execute("INSERT INTO operation_positions VALUES ('trace',7,'input_accepted:e')")
            c.execute(f"""INSERT INTO {runtime}.execution_store_meta VALUES
                       ('quota:unregistered','{{"remaining":0}}'),('quota_threshold_exempt:old','1'),
                       ('request_digest:e','original'),('started:e','{{"sequence":1}}'),('provider_event:e','{{}}'),
                       ('quota_override:r','{{}}'),('self_started_usage:expired','2020-01-01T00:00:00Z'),
                       ('self_started_usage:fresh',now()::text),('request_digest:missing','conflict')""")
            with pytest.raises(ValueError,match="orphaned request_digest"):
                migrate(c, preparation_ids=["abandoned","stalled","still-owned","ack-pending"], **names)
            assert c.execute(f"SELECT count(*) AS n FROM {runtime}.execution_store_meta").fetchone()["n"] == 9
            c.execute(f"DELETE FROM {runtime}.execution_store_meta WHERE key='request_digest:missing'")
            c.execute(f"UPDATE {runtime}.executions SET cancel_requested=2 WHERE execution_id='e'")
            with pytest.raises(ValueError, match="cancel_requested"):
                migrate(c, **names)
            c.execute(f"UPDATE {runtime}.executions SET cancel_requested=1 WHERE execution_id='e'")
            assert migrate(c, preparation_ids=["abandoned","stalled","still-owned","ack-pending"], **names) == ["abandoned","stalled"]
            assert migrate(c, preparation_ids=["abandoned","stalled","still-owned","ack-pending"], **names) == []
            stopped = c.execute(f"SELECT progress_json FROM {society}.resident_execution_work WHERE execution_id='stalled'").fetchone()[0]
            assert stopped["stop_requested_by"] == "execution_layout_migration"
            row = c.execute("SELECT * FROM executions WHERE execution_id='e'").fetchone()
            assert (row["model"],row["reasoning_effort"],row["error"]) == ("model-fixture","high","test failure")
            assert row["input_accepted"]["historical_positions"] == [{"sequence_id":"trace","ordinal":7}]
            assert c.execute("SELECT count(*) FROM operation_positions").fetchone()[0] == 0
            assert all(row[k]["at"] and row[k]["data"] for k in KINDS)
            assert c.execute("SELECT input_retry_member FROM execution_inputs").fetchone()[0]["data"]["input_message_id"] == "m"
            assert c.execute("SELECT count(*) FROM agent_operations").fetchone()[0] == 0
            q = c.execute(f"SELECT * FROM {runtime}.executions").fetchone()
            assert q["cancel_requested"] is True and q["usage_accounted"] is False
            assert q["request_digest"] == "original" and q["started"] == {"sequence":1}
            assert set(r["key"] for r in c.execute(f"SELECT key FROM {runtime}.execution_store_meta").fetchall()) == {
                "quota_override:r","self_started_usage:fresh"}
            quota = c.execute(f"SELECT * FROM {runtime}.capacity_settings").fetchone()
            assert quota["quota"] == {"remaining":0} and quota["limit_value"] is None
    finally:
        with db.connect() as c:
            for name in names.values():
                c.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')
        db.close()
