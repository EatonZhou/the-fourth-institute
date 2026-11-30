FEATURE = {
    'key': 'deliverable_archive',
    'title': 'Historical deliverable references (read-only)',
    'order': 11,
    'contributions': {
        'resource.registry_owner': 'management_portal.features.deliverable_archive.record_storage:OWNER',
        'distribution.resource_rows': 'management_portal.features.deliverable_archive.record_storage:selected_rows',
        'distribution.restore_resources': 'management_portal.features.deliverable_archive.record_storage:restore',
        'distribution.exclude_row': 'management_portal.features.deliverable_archive.record_storage:excluded_from_release',
        'resource.registry_projection': 'management_portal.features.deliverable_archive.deliverable_index:REGISTRY_PROJECTION',
        'resource.authoritative_records': 'management_portal.features.deliverable_archive.deliverable_index:AUTHORITATIVE_RECORDS',
        'permission.records': 'management_portal.features.deliverable_archive.deliverables:permission_records',
    },
    'related_types': ('deliverable',),
}
