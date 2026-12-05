"""Owned type fields in released data. Keep inventories, external documents and user text opaque."""
RELEASE_FIELDS = (
    (('feature_resolution',), 'tfi.release-feature-states.v1'),
    (('feature_resolution', 'initialization'), 'tfi.release-feature-states.v1'),
    (('resource_dependencies',), 'tfi.release-resource-dependencies.v4'),
    (('runtime_dependencies',), 'tfi.release-runtime-dependencies.v1'),
    (('anonymization',), 'tfi.release-anonymization.v1'),
    (('file_scope',), 'tfi.file-scope.v1'),
    (('minimal_seed',), 'tfi.minimal-seed.v1'),
)


def release_fields(document):
    for path, previous in RELEASE_FIELDS:
        value = document
        for field in path:
            value = value.get(field) if isinstance(value, dict) else None
        if isinstance(value, dict) and value.get('schema') == previous:
            value['schema'] = previous.rsplit('.v', 1)[0]


def preservation_fields(prepared):
    if prepared.get('schema') == 'tfi.context-preservation.v1':
        prepared['schema'] = 'tfi.context-preservation'
    seed = prepared.get('seed')
    if isinstance(seed, dict) and seed.get('schema') == 'tfi.provider-context-seed.v1':
        seed['schema'] = 'tfi.provider-context-seed'
