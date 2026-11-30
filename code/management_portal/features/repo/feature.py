FEATURE = {
    'key': 'repo',
    'title': 'Repo',
    'order': 3,
    'frontend': {'page_modules': {'repo_workspace': ('repo_workspace_page.mjs',)}},
    'contributions': {
        'web.routes': 'management_portal.features.repo.http:routes',
    },
}
