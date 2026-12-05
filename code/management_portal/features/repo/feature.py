FEATURE = {
    'key': 'repo',
    'title': 'Repo',
    'order': 3,
    'frontend': {'page_modules': {'repo_workspace': ('repo_workspace_page.mjs',)}},
    'contributions': {
        'resource.content_roots': 'management_portal.features.repo.resource_provider:content_roots',
        'web.routes': 'management_portal.features.repo.http:routes',
        'tools.declarations': 'management_portal.features.repo.tool_declarations',
        'tools.handlers': 'management_portal.features.repo.tool_handlers',
    },
}
