"""Chat facts survive the coordinated migration, live writes and retry.

:module: platform.core
"""
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.chat import placement_storage, position_index
from scripts.migrations import project_chat_facts as migration
from tests.support.chat_position_index_test_support import _message


def legacy_layout(c):
    c.executescript("""
        DROP FUNCTION project_primary_chat_input() CASCADE;
        DROP FUNCTION project_chat_placement(bigint,bigint,text[],bigint);
        DROP FUNCTION advance_chat_revision() CASCADE;
        DROP FUNCTION add_chat_transform_sources() CASCADE;
        DROP FUNCTION backfill_chat_transform_sources();
        DROP TABLE chat_transform_sources;
        DROP VIEW chat_positions;
        ALTER TABLE sequences DROP COLUMN chat_revision, DROP COLUMN projected_chat_revision, DROP COLUMN chat_floor;
        ALTER TABLE chat_message_positions DROP CONSTRAINT chat_message_positions_source_kind_check,
            ADD CHECK (source_kind IN ('segment','notice','sync'));
        INSERT INTO chat_message_positions(sequence_key,source_kind,source_key,ordinal,segment_type,message_id,message_kind)
            SELECT sequence_key,'sync',position_key('__sync__'),0,'',xmin::text,'' FROM sequences;
    """)
    for name in placement_storage.INDEXES:
        c.execute(f"DROP INDEX {name}")
    for column in placement_storage.FACT_COLUMNS | placement_storage.RESULT_COLUMNS:
        c.execute(f"ALTER TABLE chat_message_positions DROP COLUMN {column}")
    c.execute("""CREATE VIEW chat_positions AS SELECT s.sequence_id,p.source_kind,position_id(p.source_key) source_id,
        p.ordinal,p.segment_type,p.message_id,p.message_kind,p.created_at,p.actor_ref,p.business_ref,
        p.recipient_users,p.reply_to,p.reply_candidate,p.source_key,p.xmin::text AS occurrence_version
        FROM chat_message_positions p JOIN sequences s USING(sequence_key)""")


def test_migration_rechecks_traces_and_keeps_new_writes():
    store = AgentDataStore()
    rid = "resident_projection_history"
    old = store.display_chat_message(rid, _message("before-reset"))
    store.clear_chat(rid)
    for item in ("member-a", "member-b", "group", "supergroup"):
        store.display_chat_message(rid, _message(item))
    for group, members in [("group", ["member-a", "member-b"]), ("supergroup", ["group"])]:
        target = store.chat_message_provenance(rid, group)["segment_id"]
        store.merge_message_group(rid, members, target)
    store.display_chat_message(rid, {**_message("answer", role="agent"), "reply_to_message_id": "supergroup"})
    trace = store.trace_sequence_id(rid)
    expected = store.chat_final_replies_many({rid: ["member-a", "member-b", "group"]})
    assert expected[rid] == dict.fromkeys(("member-a", "member-b", "group"), ("answer", "answer"))
    with store.database.transaction() as c:
        legacy_layout(c)
        assert migration.inspect(c)["layout"] == "legacy"
    with store.database.transaction() as c:
        assert migration.install(c)["pending"] == 1
    store.display_chat_message(rid, _message("written-after-install"))
    assert migration.backfill(store.database)["pending"] == 0
    with store.database.transaction() as c:
        assert migration.install(c)["layout"] == "current"
        assert position_index.current(c, trace)
    assert migration.backfill(store.database)["pending"] == 0
    assert store.chat_final_replies_many({rid: ["member-a", "member-b", "group"]}) == expected
    assert [m["message_id"] for m in store.read_chat_messages(rid)] == ["supergroup", "answer", "written-after-install"]
    assert store.segment(old["segment_id"])["content"]
