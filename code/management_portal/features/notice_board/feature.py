FEATURE = {
    'key': 'notice_board',
    'title': 'Notice Board',
    'order': 7,
    'contributions': {
        'resource.portal_routes': 'management_portal.features.notice_board.http:RESOURCE_ROUTES',
        'web.home_panel': 'management_portal.features.notice_board.http:HOME_PANEL',
        'tools.declarations': 'management_portal.features.notice_board.instructions',
        'tools.handlers': 'management_portal.features.notice_board.web_isa',
        'mailbox.source': 'management_portal.features.notice_board.backend:MAILBOX_SOURCE',
        'permission.records': 'management_portal.features.notice_board.backend:resource_records',
        'upload.purposes': 'management_portal.features.notice_board.upload_purposes:PURPOSES',
        'distribution.resource_rows': 'management_portal.features.notice_board.store:selected_rows',
        'state.declarations': 'management_portal.features.notice_board.store:STATE',
        'resource.storage': 'management_portal.features.notice_board.store:install',
    },
}
