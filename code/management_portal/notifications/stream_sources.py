"""Deferred source triggers for conversation, chatroom and user Mailbox projections."""
from psycopg import sql
from management_common.portal.database import _database_schema
from management_common.state import changes


def _trigger(conn, schema, table, name, event, body, *, condition=""):
    target = sql.Identifier(schema, table)
    function = sql.Identifier(schema, name)
    trigger = sql.Identifier(name)
    conn.execute(sql.SQL("CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql "
                         "SET search_path=pg_catalog AS $$ BEGIN {} RETURN NULL; END $$").format(
                         function, body))
    conn.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}").format(trigger, target))
    conn.execute(sql.SQL("CREATE CONSTRAINT TRIGGER {} AFTER {} ON {} DEFERRABLE INITIALLY DEFERRED "
                         "FOR EACH ROW {} EXECUTE FUNCTION {}()").format(
                         trigger, sql.SQL(event), target, sql.SQL(condition), function))


def install_for(conn, owner, *, source_schema=None):
    schema = source_schema or _database_schema(owner)
    record = changes.qualified("record")
    if owner == "society":
        changes.track(conn, schema, "conversation_events", stream="conversation",
                      key="resident_id", events=("INSERT",), fixed_scope=schema)
        changes.track(conn, schema, "residents", stream="conversation",
                      key="resident_id", events=("DELETE",), fixed_scope=schema)
        changes.track(conn, schema, "user_pending_requests", stream="mailbox", scope="user_id",
                      key="resident_id", prefix="resident:", lower_scope=True)
        _trigger(conn, schema, "resident_mailbox", "mailbox_sender", "INSERT OR UPDATE OR DELETE",
                 sql.SQL("""DECLARE recipient text; rid text;
                    BEGIN
                        IF TG_OP='DELETE' THEN recipient:=OLD.author_id; rid:=OLD.resident_id;
                        ELSE recipient:=NEW.author_id; rid:=NEW.resident_id; END IF;
                        recipient:=lower(trim(ltrim(trim(recipient),'@＠')));
                        IF recipient<>'' THEN PERFORM {}('mailbox',recipient,'resident:'||rid,true); END IF;
                    END;""").format(record))
        _trigger(conn, schema, "lineage_human_notifications", "mailbox_human_notification",
                 "INSERT OR UPDATE OR DELETE", sql.SQL("PERFORM {}('mailbox','','*',true);").format(record))
    elif owner == "portal_ui":
        changes.track(conn, schema, "conversation_states", stream="mailbox", key="conversation_key",
                      scope="actor", lower_scope=True)
    elif owner == "chatrooms":
        members = sql.Identifier(schema, "members")
        rooms = sql.Identifier(schema, "rooms")
        changes.track(conn, schema, "members", stream="mailbox", scope="actor",
                      key="chatroom_id", prefix="chatroom:", lower_scope=True)
        _trigger(conn, schema, "rooms", "mailbox_room", "INSERT OR UPDATE",
                 sql.SQL("""PERFORM {record}('mailbox',lower(m.actor),'chatroom:'||NEW.chatroom_id,true)
                            FROM {members} m WHERE m.chatroom_id=NEW.chatroom_id;"""
                         ).format(record=record, members=members))
        _trigger(conn, schema, "rooms", "chatroom_removed", "DELETE",
                 sql.SQL("""PERFORM {record}('chatroom',OLD.chatroom_id,c.key,false)
                            FROM {feed} c WHERE stream='chatroom' AND scope=OLD.chatroom_id AND present;"""
                         ).format(record=record, feed=changes.qualified("changes")))
        _trigger(conn, schema, "message_reactions", "chatroom_reactions", "INSERT OR UPDATE OR DELETE",
                 sql.SQL("""IF TG_OP='DELETE' THEN
                            PERFORM {record}('chatroom',OLD.chatroom_id,OLD.message_id,
                                EXISTS(SELECT FROM {rooms} WHERE chatroom_id=OLD.chatroom_id));
                            ELSE PERFORM {record}('chatroom',NEW.chatroom_id,NEW.message_id,true); END IF;"""
                         ).format(record=record, rooms=rooms))
    elif owner == "agent":
        _trigger(conn, schema, "segment_relations", "chatroom_edited", "INSERT",
                 sql.SQL("""PERFORM {record}('chatroom',s.created_by_agent_id,
                         s.metadata_json#>>'{{message,message_id}}',true)
                         FROM {segments} s WHERE s.segment_key=NEW.target_segment_key
                         AND left(s.created_by_agent_id,9)='chatroom_' AND s.metadata_json#>>'{{message,message_id}}' IS NOT NULL;"""
                         ).format(record=record, segments=sql.Identifier(schema,"segments")),
                 condition="WHEN (NEW.operation_type='chat.message.update')")
        _trigger(conn, schema, "operation_positions", "chatroom_notice_edited", "UPDATE",
                 sql.SQL("""PERFORM {record}('chatroom',a.agent_id,a.metadata#>>'{{message,message_id}}',true)
                         FROM {artifacts} a WHERE a.operation_id=NEW.operation_id
                         AND left(a.agent_id,9)='chatroom_' AND a.metadata#>>'{{message,message_id}}' IS NOT NULL;"""
                         ).format(record=record, artifacts=sql.Identifier(schema,"agent_artifacts")),
                 condition="WHEN (NEW.source_kind='notice' AND NEW.operation_id IS DISTINCT FROM OLD.operation_id)")
        _trigger(conn, schema, "chat_actor_activity", "mailbox_actor_activity", "INSERT OR UPDATE OR DELETE",
                 sql.SQL("""IF TG_OP='DELETE' THEN PERFORM {record}('mailbox',lower(OLD.actor),'*',true);
                         ELSE PERFORM {record}('mailbox',lower(NEW.actor),'*',true); END IF;""").format(record=record))
