from management_common.tasks.kinds import TaskKind
from datetime import timedelta
from management_common.state.stream_sources import keyed
from management_common.state.registry import ObjectKind, Reading, StateDeclaration, Stream, StreamSource, Table

STATE = StateDeclaration(
    owner="chatrooms",
    tables=tuple(Table("chatrooms." + name, "runtime" if name=="deliveries" else "business","clear")
                 for name in ("rooms","members","deliveries","message_reactions")),
    objects=(ObjectKind("chatroom","chatrooms.rooms",
                        cascade=("chatrooms.members","chatrooms.deliveries","chatrooms.message_reactions")),),
    streams=(Stream("chatroom", "chatroom_id", "message_id"),),
    stream_sources=(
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
        keyed("mailbox", "chatrooms.members", "chatroom_id", scope='actor', prefix='chatroom:', lower=True),
        StreamSource("mailbox", "chatrooms.rooms", "mailbox_room",
                         "INSERT OR UPDATE", body="""PERFORM {record}('mailbox',lower(m.actor),'chatroom:'||NEW.chatroom_id,true)
                                    FROM {source}.members m WHERE m.chatroom_id=NEW.chatroom_id;"""),
        StreamSource("chatroom", "chatrooms.rooms", "chatroom_removed",
                         "DELETE", body="""PERFORM {record}('chatroom',OLD.chatroom_id,c.key,false)
                                    FROM {feed} c WHERE stream='chatroom' AND scope=OLD.chatroom_id AND present;"""),
        StreamSource("chatroom", "chatrooms.message_reactions", "chatroom_reactions",
                         "INSERT OR UPDATE OR DELETE", body="""IF TG_OP='DELETE' THEN
                                    PERFORM {record}('chatroom',OLD.chatroom_id,OLD.message_id,
                                        EXISTS(SELECT FROM {source}.rooms WHERE chatroom_id=OLD.chatroom_id));
                                    ELSE PERFORM {record}('chatroom',NEW.chatroom_id,NEW.message_id,true); END IF;"""),
    ),
    reads=(Reading("chatroom:","message ordinal"),),
    tasks={
        "chatroom.delivery": TaskKind("Web", timedelta(hours=168)),
    },
)
