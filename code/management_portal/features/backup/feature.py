FEATURE = {
    'key': 'backup',
    'title': 'Resource Backup',
    'order': 4,
    'frontend': {'page_modules': {'resource_backup': ('resource_backup_page.mjs',)}},
    'contributions': {
        'isa.instructions': 'management_portal.features.backup.instructions',
        'web.instructions': 'management_portal.features.backup.web_isa',
        'web.routes': 'management_portal.features.backup.http_resource_backup:routes',
        'web.navigation': 'management_portal.features.backup.http_resource_backup:NAVIGATION',
    },
}
