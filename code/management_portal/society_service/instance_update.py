"""Installed Resident panels own their portable files, never their runtime data."""
import json
from pathlib import Path

from management_common.configuration_files import atomic_json
from management_common.instance.assets import reconcile
from .resident import catalog as resident_catalog; from . import watchboard_lineage
from .resident import watchboard_domain as panels


def _declared_layout(root):
    try:
        return str(json.loads((root / 'watchboard.yaml').read_text()).get('layout') or '')
    except (OSError, ValueError, AttributeError):
        return ''


def update(instance, phase, plan):
    result = {'panels': [], 'blockers': []}
    templates = json.loads((Path(__file__).parents[1] / 'watchboards' / 'update_templates.json').read_text())
    ledger_path = instance.directory('runtime') / 'managed-watchboard-assets.json'
    ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else {}
    for resident in resident_catalog.get_catalog().all():
        if not watchboard_lineage.installed(resident):
            continue
        identity = resident['resident_id']
        root = watchboard_lineage.root(resident)
        entry = {'resident_id': identity, 'root': str(root)}
        # These are versioned product templates, selected by the layout the
        # panel declares, not by a user's title or directory name. Unknown
        # panels are validated, never replaced with the generic default or seed data.
        template = templates.get(_declared_layout(root))
        if template:
            contents = {name: json.dumps({**value, 'id': identity} if name == 'agent.yaml' else value,
                                         ensure_ascii=False, indent=2) + '\n'
                        for name, value in template.items()}
            changes = reconcile(root, contents, ledger.setdefault(identity, {}), apply=phase == 'apply')
            entry.update(changes)
            result['blockers'].extend(changes['blockers'])
        missing = [name for name in ('agent.yaml', 'watchboard.yaml') if not (root / name).is_file()]
        if missing and (not template or phase == 'verify'):
            result['blockers'].append({'resident_id': identity, 'error': 'missing_panel_assets', 'files': missing})
        if not missing:
            try:
                agent, error = panels.read_watchboard_agent_manifest(resident)
                view, view_error = panels._read_watchboard_view_manifest(resident)
                if error or view_error:
                    raise ValueError('Invalid panel declaration')
                required = []
                if agent.get('commands'):
                    required.append(agent['entrypoint'])
                    required.extend(panels._watchboard_config_paths(resident, agent))
                for name in required:
                    target = root / name
                    if not target.resolve().is_relative_to(root.resolve()) or not target.is_file():
                        raise ValueError('Panel dependency is missing or outside its root')
                entry['validated'] = ['agent.yaml', 'watchboard.yaml', *required]
            except (ValueError, OSError) as exc:
                result['blockers'].append({'resident_id': identity, 'error': type(exc).__name__})
        result['panels'].append(entry)
    if phase == 'apply':
        atomic_json(ledger_path, ledger)
    return result
