FEATURE = {
    'key': 'pulse',
    'title': 'Pulse',
    'order': 9,
    'contributions': {
        'tools.handlers': 'management_portal.features.pulse.tools',
        'tools.declarations': 'management_portal.features.pulse.tool_declarations',
        'resource.storage': 'management_portal.features.pulse.publication_store:install',
    },
}
