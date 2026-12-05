FEATURE = {
    'key': 'chatroom',
    'title': 'Chatroom',
    'order': 8,
    'frontend': {'named_modules': {'chatroom': 'portal_chatroom_view.js'}},
    'contributions': {
        'state.declarations': 'management_portal.features.chatroom.declaration:STATE',
        'isa.instructions': 'management_portal.features.chatroom.instructions',
        'web.instructions': 'management_portal.features.chatroom.web_isa',
        'mailbox.source': 'management_portal.features.chatroom.backend:MAILBOX_SOURCE',
        'permission.records': 'management_portal.features.chatroom.backend:resource_records',
        'resident.inputs': 'management_portal.features.chatroom.backend',
        'conversation.forwarding': 'management_portal.features.chatroom.backend',
        'business_tasks.handlers.Web': 'management_portal.features.chatroom.backend:register_handlers',
        'resource.storage': 'management_portal.features.chatroom.store:install',
    },
}
