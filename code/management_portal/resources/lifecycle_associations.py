"""Find the owner of a lazy persistent-root allocation."""
from pathlib import Path

from management_common.directory.paths import location_key
from management_portal.resources import project_registry
from .registry_store import get_registry_store
from .workspace.store import get_workspace_store


def project_root_owner(path):
    """Only an exact registered Project root, never a child or guessed prefix."""
    target = location_key(Path(path))
    document = get_registry_store().get(project_registry.COLLECTION, project_registry.DOCUMENT_ID) or {}
    for project in document.get('projects', []):
        root = project_registry.runtime_path(project.get('path'))
        if root is not None and location_key(root) == target and project.get('directory') == {'owner_id': project['id']}:
            return project['id']
    return ''
