"""Initialize a generated minimal seed with the current domain owners.

This runs only in the installer's new-instance process before history-freeze
verification. It contains no source users, accounts, grants or task history.
Existing projects and permission facts are never replaced on a retry.
"""
import re


def initialize(manifest, instance):
    seed = manifest.get('minimal_seed')
    if not isinstance(seed, dict) or set(seed) != {'schema', 'source_sha256', 'projects'}:
        raise ValueError('Invalid minimal seed declaration')
    if seed['schema'] != 'tfi.minimal-seed' or not re.fullmatch('[0-9a-f]{64}', seed['source_sha256']):
        raise ValueError('Invalid minimal seed identity')
    if instance.document.get('seed_version') != manifest.get('run_id'):
        raise ValueError('Minimal seed does not belong to this installation')
    from management_portal.resources import project_registry
    projects = seed['projects']
    ids = []
    for project in projects:
        if (set(project) != {'id', 'description', 'optional'}
                or project_registry.clean_new_project_id(project['id']) != project['id']
                or project['id'] in ids or type(project['optional']) is not bool):
            raise ValueError('Invalid minimal seed project')
        ids.append(project['id'])
        directory = instance.area('projects') / project['id']
        if directory.is_symlink() or not (directory / 'summary.md').is_file():
            raise ValueError('Minimal project content is missing')
    # Install each domain before the first business read or background task.
    # Resource also installs Directory, Permission and Workbench declarations.
    from management_portal.resources.storage import install_resource_storage
    from management_portal.society_service.startup import install as install_society
    from management_portal.execution.schema import install_execution_schema
    install_resource_storage()
    install_society()
    install_execution_schema()
    with project_registry.mutate() as document:
        existing = {p['id'] for p in document['projects']}
        for project in projects:
            if project['id'] in existing:
                continue
            identity = project['id']
            directory = instance.area('projects') / identity
            for name in ('agents', 'knowledge_base'):
                (directory / name).mkdir(exist_ok=True)
            from management_portal.resources.workspace_seed import create_workspace_folder
            if not (directory / 'workspace').exists():
                create_workspace_folder(directory / 'workspace', 'Project', description=project['description'])
            document['projects'].append({
                'id': identity, 'path': 'projects:' + identity, 'status': 'active',
                'project_type': 'academic' if project['optional'] else 'company', 'description': project['description'],
                'ddl': '', 'tags': [], 'directory': {'owner_id': identity},
            })
    return {'status': 'initialized', 'projects': ids, 'work_dispatched': False}
