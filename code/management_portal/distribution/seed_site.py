"""First-login surfaces for minimal installations before a team is configured.

These are native views, not Workbench resources or activation receipts. They
use the existing release API and yield to an explicitly activated Workbench.
"""
import re


def entry(actor, *, packaging=False):
    if not actor:
        raise PermissionError('Login required')
    from management_common.instance_manifest import load
    if not re.fullmatch(r'minimal-[0-9a-f]{24}', str(load().document.get('seed_version', ''))):
        return None
    from management_portal.workbench_projections.store import Store
    with Store().connect() as connection:
        if connection.execute("SELECT 1 FROM native_entrypoints WHERE name='development'").fetchone():
            return None
    return {'schema': 'tfi.installation-view.v1', 'view': 'packaging' if packaging else 'development',
            'module': '/static/minimal_installation.js'}
