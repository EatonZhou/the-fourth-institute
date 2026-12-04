FEATURE = {
    'key': 'telepus',
    'title': 'Telepus',
    'order': 10,
    'services': {
        'telepus-telegram-router': {
            'module': 'management_portal.features.telepus.router_service',
            'dependencies': ('postgres', 'nats', 'resource', 'execution', 'society'),
        },
        'telepus-portal-refresh': {
            'module': 'management_portal.features.telepus.refresh_service',
            'dependencies': ('postgres', 'nats', 'resource', 'execution', 'society'),
        },
        'telepus-weixin-router': {
            'module': 'management_portal.features.telepus.weixin_service',
            'dependencies': ('postgres', 'nats', 'resource', 'execution', 'society'),
        },
    },
    'contributions': {
        'business_tasks.handlers': 'management_portal.features.telepus.telegram_outbox:register_handlers',
        'tools.handlers': 'management_portal.features.telepus.tools',
        'tools.declarations': 'management_portal.features.telepus.tool_declarations',
        'web.page_tools': 'management_portal.features.telepus.page_access:PAGE_TOOLS',
        'watchboard.application': 'management_portal.features.telepus.watchboard',
        'user.deleted': 'management_portal.features.telepus.watchboard:remove_user_contacts',
        'instance.update': 'management_portal.features.telepus.instance_update:update',
        'resource.storage': 'management_portal.features.telepus.contacts_store:install',
    },
}
