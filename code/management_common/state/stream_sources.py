"""Core change streams. Feature owners contribute additional sources to the same streams."""
from .registry import StreamSource


def keyed(stream, table, key, *, scope="", prefix="", events="INSERT OR UPDATE OR DELETE",
          keep=False, lower=False, fixed_scope=""):
    return StreamSource(stream, table, "changes_" + stream.replace("-", "_"), events,
                        args=(stream, scope, key, prefix, "keep" if keep else "",
                              "lower" if lower else "", fixed_scope))


CORE_SOURCES = (
    keyed("conversation", "society.conversation_events", "resident_id", events='INSERT', fixed_scope=None),
    keyed("conversation", "society.residents", "resident_id", events='DELETE', fixed_scope=None),
    keyed("mailbox", "society.user_pending_requests", "resident_id", scope='user_id', prefix='resident:', lower=True),
    StreamSource("mailbox", "society.resident_mailbox", "mailbox_sender",
                     "INSERT OR UPDATE OR DELETE", body="""DECLARE recipient text; rid text;
                        BEGIN
                            IF TG_OP='DELETE' THEN recipient:=OLD.author_id; rid:=OLD.resident_id;
                            ELSE recipient:=NEW.author_id; rid:=NEW.resident_id; END IF;
                            recipient:=lower(trim(ltrim(trim(recipient),'@＠')));
                            IF recipient<>'' THEN PERFORM {record}('mailbox',recipient,'resident:'||rid,true); END IF;
                        END;"""),
    StreamSource("mailbox", "society.lineage_human_notifications", "mailbox_human_notification",
                     "INSERT OR UPDATE OR DELETE", body="""PERFORM {record}('mailbox','','*',true);"""),
    keyed("mailbox", "portal_ui.conversation_states", "conversation_key", scope='actor', lower=True),
    StreamSource("chatroom", "agent.segment_relations", "chatroom_edited",
                     "INSERT",
                     condition="NEW.operation_type='chat.message.update'", body="""PERFORM {record}('chatroom',s.created_by_agent_id,
                             s.metadata_json#>>'{{message,message_id}}',true)
                             FROM {source}.segments s WHERE s.segment_key=NEW.target_segment_key
                             AND left(s.created_by_agent_id,9)='chatroom_' AND s.metadata_json#>>'{{message,message_id}}' IS NOT NULL;"""),
    StreamSource("chatroom", "agent.operation_positions", "chatroom_notice_edited",
                     "UPDATE",
                     condition="NEW.source_kind='notice' AND NEW.operation_id IS DISTINCT FROM OLD.operation_id", body="""PERFORM {record}('chatroom',a.agent_id,a.metadata#>>'{{message,message_id}}',true)
                             FROM {source}.agent_artifacts a WHERE a.operation_id=NEW.operation_id
                             AND left(a.agent_id,9)='chatroom_' AND a.metadata#>>'{{message,message_id}}' IS NOT NULL;"""),
    StreamSource("mailbox", "agent.chat_actor_activity", "mailbox_actor_activity",
                     "INSERT OR UPDATE OR DELETE", body="""IF TG_OP='DELETE' THEN PERFORM {record}('mailbox',lower(OLD.actor),'*',true);
                             ELSE PERFORM {record}('mailbox',lower(NEW.actor),'*',true); END IF;"""),
)
