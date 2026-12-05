from management_common.state.stream_sources import keyed
from management_common.state.registry import ObjectKind, Reading, StateDeclaration, StreamSource, Table

STATE = StateDeclaration(
    owner="chatrooms",
    tables=tuple(Table("chatrooms." + name, "runtime" if name=="deliveries" else "business","clear")
                 for name in ("rooms","members","deliveries","message_reactions")),
    objects=(ObjectKind("chatroom","chatrooms.rooms",
                        cascade=("chatrooms.members","chatrooms.deliveries","chatrooms.message_reactions")),),
    stream_sources=(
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
    tasks=("chatroom.delivery",),
)
