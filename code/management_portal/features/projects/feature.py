FEATURE = {
    'key': 'projects',
    'title': 'Projects',
    'order': 1,
    'frontend': {'page_modules': {'projects': ('projects_page.mjs',)}},
    'contributions': {
        'web.routes': 'management_portal.features.projects.http:routes',
        'web.navigation': 'management_portal.features.projects.http:NAVIGATION',
        'resource.portal_routes': 'management_portal.features.projects.http:RESOURCE_ROUTES',
        'tools.declarations': 'management_portal.features.projects.map_instructions',
        'tools.handlers': 'management_portal.features.projects.map_web_isa',
        'permission.records': 'management_portal.features.projects.map_store:permission_records',
        'project.relations': 'management_portal.features.projects.map_store:project_relations',
        'workflow.script_migration': 'management_portal.features.projects.map_automation:migrate_digest_script',
        'report.research_map': 'management_portal.features.projects.map_web_isa:get_research_map',
        'resource.storage': 'management_portal.features.projects.map_store:install',
    },
}
