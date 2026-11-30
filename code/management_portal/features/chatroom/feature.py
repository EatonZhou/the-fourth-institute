FEATURE = {
    'key': 'chatroom',
    'title': 'Chatroom',
    'order': 8,
    'contributions': {
        'isa.instructions': 'management_portal.features.chatroom.instructions',
        'web.instructions': 'management_portal.features.chatroom.web_isa',
        'mailbox.source': 'management_portal.features.chatroom.backend:MAILBOX_SOURCE',
        'permission.records': 'management_portal.features.chatroom.backend:resource_records',
        'resident.inputs': 'management_portal.features.chatroom.backend',
        'conversation.forwarding': 'management_portal.features.chatroom.backend',
        'resource.storage': 'management_portal.features.chatroom.store:install',
    },
}
