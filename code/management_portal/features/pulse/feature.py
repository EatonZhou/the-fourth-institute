FEATURE = {
    'key': 'pulse',
    'title': 'Pulse',
    'order': 9,
    'frontend': {
        'home_panels': ('home_pulse_panels.html',),
        'named_modules': {'pulse': 'home_pulse.js'},
    },
    'contributions': {
        'state.declarations': 'management_portal.features.pulse.state_inventory:STATE',
        'tools.handlers': 'management_portal.features.pulse.tools',
        'tools.declarations': 'management_portal.features.pulse.tool_declarations',
        'resource.storage': 'management_portal.features.pulse.publication_store:install',
    },
}
