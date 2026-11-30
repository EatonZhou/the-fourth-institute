FEATURE = {
    'key': 'article',
    'title': 'Article',
    'order': 2,
    'contributions': {
        'web.routes': 'management_portal.features.article.http:routes',
        'resource.registry_projection': 'management_portal.features.article.resource_index:REGISTRY_PROJECTION',
        'resource.article_registration': 'management_portal.features.article.auto_registration:SOURCE',
        'resource.article_restore_reads': 'management_portal.features.article.restore_readers:SOURCE',
        'upload.purposes': 'management_portal.features.article.upload_purposes:PURPOSES',
        'resource.storage': 'management_portal.features.article.storage_installation:install',
    },
}
