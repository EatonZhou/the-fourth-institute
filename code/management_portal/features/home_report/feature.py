FEATURE = {
    'key': 'home_report',
    'title': 'Persistent Reports',
    'order': 12,
    'contributions': {
        'web.routes': 'management_portal.features.home_report.http:routes',
        'resource.registry_projection': 'management_portal.features.home_report.store:REGISTRY_PROJECTION',
        'permission.records': 'management_portal.features.home_report.store:permission_records',
        'resource.portal_routes': 'management_portal.features.home_report.http:RESOURCE_ROUTES',
        'web.home_explanation_routes': 'management_portal.features.home_report.home_explanation_http:routes',
    },
    'related_types': ('report',),
    'requires': ('projects',),
}
