FEATURE = {
    'key': 'project_resources',
    'title': 'Project resources',
    'order': 15,
    'contributions': {
        'resource.authoritative_records': 'management_portal.features.project_resources.project_resource_index:AUTHORITATIVE_RECORDS',
        'resource.index_formatters': 'management_portal.features.project_resources.project_resource_index:INDEX_FORMATTERS',
    },
}
