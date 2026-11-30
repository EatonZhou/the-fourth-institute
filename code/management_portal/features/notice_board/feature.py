FEATURE = {
    'key': 'notice_board',
    'title': 'Notice Board',
    'order': 7,
    'contributions': {
        'web.routes': 'management_portal.features.notice_board.http:routes',
        'resource.portal_routes': 'management_portal.features.notice_board.http:RESOURCE_ROUTES',
        'web.home_panel': 'management_portal.features.notice_board.http:HOME_PANEL',
        'web.lifespan': 'management_portal.features.notice_board.classifier:web_lifespan',
        'tools.declarations': 'management_portal.features.notice_board.instructions',
        'tools.handlers': 'management_portal.features.notice_board.web_isa',
        'mailbox.source': 'management_portal.features.notice_board.backend:MAILBOX_SOURCE',
        'permission.records': 'management_portal.features.notice_board.backend:resource_records',
        'application.targets': 'management_portal.features.notice_board.classifier:APPLICATION_TARGETS',
        'upload.purposes': 'management_portal.features.notice_board.upload_purposes:PURPOSES',
        'resource.storage': 'management_portal.features.notice_board.store:install',
    },
}
