FEATURE = {
    'key': 'telepus',
    'requires': ('chatroom',),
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
        'chatroom.bridge_members': 'management_portal.features.telepus.group_setup:bridge_members',
        'chatroom.external_source': 'management_portal.features.telepus.telegram_room:external_source',
        'chatroom.human_post': 'management_portal.features.telepus.telegram_room:on_post',
        'state.declarations': 'management_portal.features.telepus.declaration:STATE',
        'state.cleanup.Web.telepus:resident': 'management_portal.features.telepus.derived_rows:cleanup_objects',
        'business_tasks.handlers.Web': 'management_portal.features.telepus.telegram_outbox:register_handlers',
        'tools.handlers': 'management_portal.features.telepus.tools',
        'tools.declarations': 'management_portal.features.telepus.tool_declarations',
        'web.routes': 'management_portal.features.telepus.http:routes',
        'web.page_tools': 'management_portal.features.telepus.page_access:PAGE_TOOLS',
        'watchboard.application': 'management_portal.features.telepus.watchboard',
        'state.cleanup.Web.telepus:user': 'management_portal.features.telepus.watchboard:cleanup_deleted_users',
        'instance.update': 'management_portal.features.telepus.instance_update:update',
        'resource.storage': 'management_portal.features.telepus.contacts_store:install',
    },
}
