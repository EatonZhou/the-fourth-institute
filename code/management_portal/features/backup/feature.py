FEATURE = {
    'key': 'backup',
    'title': 'Resource Backup',
    'order': 4,
    'contributions': {
        'web.routes': 'management_portal.features.backup.http_resource_backup:routes',
        'web.navigation': 'management_portal.features.backup.http_resource_backup:NAVIGATION',
    },
}
