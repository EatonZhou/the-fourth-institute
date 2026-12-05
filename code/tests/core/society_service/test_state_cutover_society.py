"""Exercise the offline conversion in a private schema on the disposable pytest database."""
import os
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest

from management_common.async_questions import question_answer_id
from scripts.migrations import state_cutover_society as migration


@pytest.fixture
def old_schema(monkeypatch):
    schema = "society_cutover_" + uuid4().hex
    monkeypatch.setattr(migration, "_database_schema", lambda _: schema)
    with psycopg.connect(os.environ["PORTAL_POSTGRES_TEST_DSN"], row_factory=dict_row) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(schema)))
        conn.execute("""
            CREATE TABLE lineages(lineage_id text PRIMARY KEY);
            INSERT INTO lineages VALUES ('l');
            CREATE TABLE conversation_states(resident_id text PRIMARY KEY,cursor bigint NOT NULL);
            CREATE TABLE conversation_events(resident_id text,cursor bigint,event_type text,subject_id text,
                occurred_at timestamptz,payload_json jsonb NOT NULL,PRIMARY KEY(resident_id,cursor));
            CREATE TABLE conversation_question_closures(resident_id text,answer_message_id text,
                closed_by text,closed_at timestamptz,PRIMARY KEY(resident_id,answer_message_id));
            CREATE TABLE event_source_progress(lineage_id text,source_id text,checkpoint_json jsonb);
            CREATE TABLE pending_event_deliveries(lineage_id text,wire_id text,claim_token text,position int,delivery_json jsonb);
        """)
        try:
            yield conn
        finally:
            conn.rollback()


def test_history_preserved_after_repeated_conversion(old_schema):
    conn = old_schema
    slot = question_answer_id("r","source")
    conn.execute("INSERT INTO conversation_states VALUES ('r',1)")
    conn.execute("""INSERT INTO conversation_question_closures VALUES
                  ('r',%s,'user','2026-10-01'),('r','other-slot','owner','2026-10-02')""", (slot,))
    conn.execute("""INSERT INTO conversation_events VALUES
                  ('r',1,'conversation.message.updated','source','2026-10-01','{"question_card_closed":true}')""")
    conn.execute("""INSERT INTO event_source_progress VALUES('l','wire','{"paused":true}');
                    INSERT INTO pending_event_deliveries VALUES('l','wire','claim',3,'{"event":"one"}');""")
    for _ in range(2):
        migration.migrate(conn)
        migration.verify(conn)
    heads = conn.execute("SELECT cursor,subject_id,payload_json->>'closed_by' actor FROM conversation_events ORDER BY cursor").fetchall()
    assert heads == [dict(cursor=1,subject_id=slot,actor="user"),dict(cursor=2,subject_id="other-slot",actor="owner")]
    rows = conn.execute("SELECT collection,key,secondary,position,payload FROM lineage_program_work ORDER BY collection").fetchall()
    assert rows == [dict(collection='event_sources',key='wire',secondary='',position=0,payload={"paused": True}),
                    dict(collection='event_wires',key='wire',secondary='claim',position=3,payload={"event":"one"})]


def test_unmatched_close_aborts_conversion(old_schema):
    conn = old_schema
    conn.execute("""INSERT INTO conversation_events VALUES
                  ('r',1,'conversation.message.updated','unknown','2026-10-01','{"question_card_closed":true}')""")
    with pytest.raises(ValueError, match="no unique matching"), conn.transaction():
        migration.migrate(conn)
    assert conn.execute("SELECT to_regclass('conversation_question_closures') AS t").fetchone()["t"]


def test_fragments_require_registered_matching_project_author_and_body(old_schema, tmp_path):
    from psycopg.types.json import Jsonb
    from management_portal.resources.registry_store import collection_table

    conn = old_schema
    conn.execute("""ALTER TABLE lineages ADD project_id text DEFAULT 'project';
                    CREATE TABLE lineage_fragments(fragment_id text PRIMARY KEY,lineage_id text,content text,
                        created_by text,updated_by text,created_at timestamptz,updated_at timestamptz);
                    CREATE TABLE lineage_fragment_attachments(fragment_id text REFERENCES lineage_fragments);
                    INSERT INTO lineage_fragments VALUES('fragment_123456789012','l','original','original author',
                        'editor','2026-02-02','2026-08-11')""")
    table = sql.Identifier(collection_table("knowledge"))
    conn.execute(sql.SQL("CREATE TABLE {}(collection text, document_id text, document_json jsonb)").format(table))
    request, = migration.fragment_requests(conn)
    with pytest.raises(ValueError, match="requires registered"), conn.transaction():
        migration.migrate(conn)
    resource_id = "concept_719e595b0020"
    assert "resource_id" not in request
    path = tmp_path / ("20261205__concept__" + request["payload"]["title"].replace(" ", "_") + "__" + resource_id + ".md")
    conn.execute(sql.SQL("INSERT INTO {} VALUES('knowledge', %s, %s)").format(table),
                 (resource_id, Jsonb({"directory": {"owner_id": resource_id}, "directories": [{"path": str(path)}]})))
    header = f"---\nkb_id: {resource_id}\nproject: project\ntype: concept\n---\n"
    path.write_text(header + "wrong body", encoding="utf-8")
    with pytest.raises(ValueError, match="does not preserve"), conn.transaction():
        migration.migrate(conn)
    body = request["payload"]["body"]
    assert "original author" in body and "editor" in body and "\noriginal\n" in body
    path.write_text(header + body + "\n", encoding="utf-8")
    another = "concept_291cdd705aa0"
    duplicate = path.with_name(path.name.replace(resource_id, another))
    duplicate.write_text(header.replace(resource_id, another) + body + "\n", encoding="utf-8")
    conn.execute(sql.SQL("INSERT INTO {} VALUES('knowledge', %s, %s)").format(table),
                 (another, Jsonb({"directory": str(duplicate), "directories": [{"path": str(duplicate)}]})))
    with pytest.raises(ValueError, match="unique copy"), conn.transaction():
        migration.migrate(conn)
    conn.execute(sql.SQL("DELETE FROM {} WHERE document_id=%s").format(table), (another,))
    migration.migrate(conn)
    assert migration.fragment_requests(conn) == []
    migration.migrate(conn)
    migration.verify(conn)


def test_workspace_fences_enforce_typed_deletion_and_keep_move_reservations(old_schema, monkeypatch):
    from management_portal.society_service import workspace_dependencies
    from psycopg.errors import CheckViolation

    conn = old_schema
    schema = conn.execute("SELECT current_schema() AS name").fetchone()["name"]
    monkeypatch.setattr(workspace_dependencies, "_database_schema", lambda _: schema)
    conn.execute("""CREATE TABLE residents(resident_id text PRIMARY KEY, owned_workspace_id text);
                    CREATE TABLE workspaces(workspace_id text PRIMARY KEY);
                    CREATE TABLE resident_workspace_bindings(resident_id text REFERENCES residents, workspace_id text);
                    CREATE TABLE deleted_identities(kind text,resource_id text,PRIMARY KEY(kind,resource_id));
                    INSERT INTO workspaces VALUES ('w');
                    INSERT INTO deleted_identities VALUES ('other','w')""")
    with conn.cursor(row_factory=dict_row) as cur:
        migration._owned_foreign_keys(cur)
        migration._workspace_fences(cur)
        migration._workspace_fences(cur)
    conn.execute("INSERT INTO residents VALUES ('r','w')")
    conn.execute("INSERT INTO resident_workspace_bindings VALUES ('r','w')")
    conn.execute("INSERT INTO deleted_identities VALUES ('workspace','w')")
    with pytest.raises(CheckViolation), conn.transaction():
        conn.execute("INSERT INTO residents VALUES ('r2','w')")
    with pytest.raises(CheckViolation), conn.transaction():
        conn.execute("INSERT INTO resident_workspace_bindings VALUES ('r','missing')")
    conn.execute("INSERT INTO workspaces VALUES ('w2')")
    conn.execute("""INSERT INTO workspace_move_scopes VALUES ('move',ARRAY['w2'],'[]')""")
    with pytest.raises(CheckViolation, match="reserved for directory move"), conn.transaction():
        conn.execute("INSERT INTO resident_workspace_bindings VALUES ('r','w2')")
    conn.execute("DELETE FROM residents WHERE resident_id='r'")
    assert not conn.execute("SELECT 1 FROM resident_workspace_bindings").fetchone()


def test_facade_expiry_preserves_claims_and_groups_sender_notices(old_schema, monkeypatch):
    from management_common.state import reads
    from management_portal.execution import transaction_facts
    conn = old_schema
    schema = conn.execute("SELECT current_schema() AS name").fetchone()["name"]
    monkeypatch.setattr(transaction_facts, "_database_schema", lambda _: schema)
    monkeypatch.setattr(reads, "_names", lambda: ('viewer_states','viewer_sequence'))
    conn.execute("""
        CREATE TABLE family_residents(resident_id text,role text);
        CREATE TABLE conversation_input_states(resident_id text,message_id text,state text,group_id text,
            updated_at timestamptz,error_json jsonb,PRIMARY KEY(resident_id,message_id));
        CREATE TABLE resident_mailbox(resident_id text,message_id text,place text,position bigint,group_id text,
            author_id text,accepted_at timestamptz,updated_at timestamptz,message_json jsonb,item_json jsonb);
        CREATE TABLE resident_execution_work(resident_id text,input_message_id text);
        CREATE TABLE input_scopes(resident_id text,message_id text);
        CREATE TABLE trigger_path_steps(node_id text,input_message_id text,kind text);
        CREATE TABLE family_chat_inputs(facade_id text,message_id text,solo_member_id text,muted_member_ids text[]);
        CREATE TABLE family_relay_entries(resident_id text,message_id text);
        CREATE TABLE agent_trace_ids(agent_id text,trace_sequence_id bigint);
        CREATE TABLE chat_positions(sequence_id bigint,message_id text,message_kind text,actor_ref text,business_ref text,created_at timestamptz);
        CREATE TABLE lineage_shared_state(lineage_id text,cells_json jsonb);
        CREATE TABLE lineage_human_notifications(lineage_id text,notifications_json jsonb);
        CREATE TABLE residents(resident_id text,deleted_at timestamptz);
        CREATE TABLE user_accounts(username text,status text);
        CREATE SEQUENCE viewer_sequence;
        CREATE TABLE viewer_states(actor text,conversation_key text,alert_position bigint,alert_ref text,alerted_at timestamptz,
            revision bigint,dismissed_through bigint, PRIMARY KEY(actor,conversation_key));
        ALTER TABLE conversation_states ALTER cursor SET DEFAULT 0""")
    cohort = migration._FACADE_COHORT
    for rid, mid, sender, at in cohort:
        conn.execute("INSERT INTO conversation_input_states VALUES(%s,%s,'queued',NULL,%s,'{}')",(rid,mid,at))
        seq = int(rid.split("_")[1],16)
        conn.execute("INSERT INTO chat_positions VALUES(%s,%s,'user_message',%s,NULL,%s)",(seq,mid,sender,at))
    for rid in {row[0] for row in cohort}:
        conn.execute("INSERT INTO family_residents VALUES (%s,'facade')", (rid,))
        conn.execute("INSERT INTO agent_trace_ids VALUES (%s,%s)",(rid,int(rid.split("_")[1],16)))
    protected = "msg_1c79746991493ab56c4c67555027e134"
    for rid, mid, sender, at in cohort:
        if mid == protected:
            conn.execute("INSERT INTO family_relay_entries VALUES(%s,%s)",(rid,mid))
    for sender in {row[2] for row in cohort}:
        if sender.startswith("resident_"):
            conn.execute("INSERT INTO residents VALUES (%s,NULL)",(sender,))
        else:
            conn.execute("INSERT INTO user_accounts VALUES (%s,'active')",(sender,))
    with conn.cursor(row_factory=dict_row) as cur:
        migration._expire_facades(cur)
        migration._expire_facades(cur)
    assert conn.execute("SELECT count(*) AS n FROM conversation_input_states WHERE state='cancelled'").fetchone()["n"] == 33
    assert conn.execute("SELECT state FROM conversation_input_states WHERE message_id=%s",(protected,)).fetchone()["state"]=="queued"
    assert conn.execute("SELECT count(*) AS n FROM resident_mailbox WHERE place='info'").fetchone()["n"] == 2
    assert conn.execute("SELECT count(*) AS n FROM viewer_states").fetchone()["n"] == 2
    assert conn.execute("SELECT jsonb_array_length(notifications_json->'notifications') n FROM lineage_human_notifications").fetchone()["n"] == 2
