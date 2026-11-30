FEATURE = {
    'key': 'test_framework',
    'title': 'Test',
    'order': 6,
    'frontend': {'page_modules': {'test_demo_components': ('test_demo_components_page.mjs',)},
                 'public_static': ('portal_demo_player.js',)},
    'contributions': {
        'web.routes': 'management_portal.features.test_framework.web:routes',
        'web.lifespan': 'management_portal.features.test_framework.api:start_runtime',
        'web.native_view': 'management_portal.features.test_framework.web:NATIVE_VIEW',
        'workbench.builtin': 'management_portal.features.test_framework.workflows:BUILTIN',
        'workbench.workflows.test': 'management_portal.features.test_framework.workflows:definitions',
        'resource.index_adapters': 'management_portal.features.test_framework.resource_index:ADAPTERS',
        'application.targets': 'management_portal.features.test_framework.tau_runtime:APPLICATION_TARGETS',
        'distribution.tau_usage_report': 'management_portal.features.test_framework.tau_usage_report:usage_report',
        'maintenance.test_runs': 'management_portal.features.test_framework.records:maintain_run_records',
    },
    'presentation_feature': 'test_view',
}
