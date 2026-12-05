from management_common.state.registry import ObjectKind, Reading, StateDeclaration, Stream, Table

STATE = StateDeclaration(
    owner="chatrooms",
    tables=tuple(Table("chatrooms." + name, "runtime" if name=="deliveries" else "business","clear")
                 for name in ("rooms","members","deliveries","message_reactions")),
    objects=(ObjectKind("chatroom","chatrooms.rooms",
                        cascade=("chatrooms.members","chatrooms.deliveries","chatrooms.message_reactions")),),
    streams=(Stream("chatroom",("chatrooms.message_reactions","agent.segment_relations","agent.operation_positions"),
                    "chatroom_id","message_id"),
             Stream("mailbox", ("chatrooms.rooms","chatrooms.members"), "member", "chatroom:<chatroom_id>")),
    reads=(Reading("chatroom:","message ordinal"),),
    tasks=("chatroom.delivery",),
)
