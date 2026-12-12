"""Initialize declared defaults on an explicitly supplied independent database.

No source connection, credentials, service startup, job dispatch or global
runtime settings client is used. The installer owns target validation,
backup/restore, its transaction boundary and the no-active-work check.
"""

from management_portal.hatg import installation_receipts
from management_portal.society_service.lineage import release_initialization as target_switches
from contextlib import contextmanager
import json
from pathlib import Path

from psycopg import sql
from psycopg.rows import dict_row


class _TargetDatabase:
    def __init__(self, connection, schema):
        self.connection, self.schema = connection, schema

    @contextmanager
    def transaction(self):
        with self.connection.transaction():
            with self.connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(self.schema)))
                cursor.execute('SHOW search_path')
                old = cursor.fetchone()['search_path']
                cursor.execute('SELECT set_config(%s,%s,true)', ('search_path', self.schema))
                try:
                    yield cursor
                finally:
                    cursor.execute('SELECT set_config(%s,%s,true)', ('search_path', old))


def restore_lineage_events(manifest, connection):
    """Open fresh ordinary-team admission once, retaining all local choices.

    Frozen checkpoints, not historical queues, are the only input. Timers and
    explicitly managed feature sources keep their own initialization policy.
    This also serves the explicit repair command for older installations.
    """
    from .features import SYSTEM

    if manifest.get('history_freeze', {}).get('event_sources_paused') is not True:
        return {'status': 'not_declared', 'event_sources': [], 'work_dispatched': False}
    identity = 'ordinary_lineage_events'
    actions = manifest.get('feature_resolution', {}).get('initialization', {}).get('actions', [])
    managed = {event['source_id'] for action in actions for event in action.get('event_sources', [])}
    managed.update(component['id'] for action in actions
                   for component in (action.get('binding') or {}).get('components', [])
                   if component.get('kind') == 'event_source')
    with connection.transaction():
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended('tfi.feature-initialization',0))")
            installation_receipts.install(cursor)
            receipts = installation_receipts.completed(cursor)
            if identity in receipts:
                return {'status': 'preserved_existing', 'event_sources': [], 'work_dispatched': False}
            evidence = receipts.get('selected_lineage_events', {})
            previously_restored = {(event['lineage_id'], event['source_id']) for event in evidence.get('event_sources', [])}
            events = target_switches.restore_events(cursor, managed, previously_restored, SYSTEM)
            evidence = {'status': 'applied', 'event_sources': events, 'work_dispatched': False}
            installation_receipts.commit(cursor, identity, evidence)
            return evidence


def initialize(manifest, connection, instance, *, site_config_path=None):
    """Apply a bundle's feature defaults to a newly created instance; return evidence.

    ``connection`` must be the installer-owned connection to the new database
    and ``instance`` its validated manifest. Call after history freeze
    verification and before services. The example instance's content is used
    only at creation; code updates never re-run this. A repeated call on the
    same database keeps defaults already recorded in the installation receipts.
    """
    resolution = manifest.get('feature_resolution') or {}
    if not resolution:
        return {'status': 'not_declared', 'features': [], 'lineage_timer_required': False,
                'lineage_timer_sources': [], 'work_dispatched': False}
    if resolution.get('valid') is not True or resolution.get('conflicts'):
        raise ValueError('Feature initialization contains unresolved conflicts')
    actions = resolution.get('initialization', {}).get('actions', [])
    supported = {'execution_setting','application_admission','lineage_events','telepus_services',
                 'native_component_switch'}
    if any(a.get('adapter') not in supported or type(a.get('effective_enabled')) is not bool for a in actions):
        raise ValueError('Unknown or unresolved feature initialization adapter')
    if any(a.get('workflow_binding') or a['adapter'] == 'native_component_switch' for a in actions) and site_config_path is None:
        raise ValueError('Installed workflow switches require the explicit target site_config_path')
    site_path = Path(site_config_path) if site_config_path is not None else None
    site = json.loads(site_path.read_text(encoding='utf-8')) if site_path and site_path.exists() else {}
    site_changed = False
    results = []
    with connection.transaction():
        with connection.cursor(row_factory=dict_row) as c:
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended('tfi.feature-initialization',0))")
            installation_receipts.install(c)
            applied = installation_receipts.completed(c)
            native_plans = {}
            for action in actions:
                if action['adapter'] == 'native_component_switch':
                    native_plans[action['id']] = target_switches.plan(action, c, site, preserve=action['id'] in applied)
            for action in actions:
                identity, adapter = action['id'], action['adapter']
                evidence = {**action, 'status': 'applied'}
                if adapter == 'native_component_switch':
                    native, changed = target_switches.apply(action, native_plans[identity], c, site)
                    evidence.update(native)
                    site_changed |= changed
                    if action['missing_requirements'] and evidence['status'] == 'applied':
                        evidence['status'] = 'needs_configuration'
                    if identity not in applied and evidence['status'] != 'needs_configuration':
                        installation_receipts.commit(c, identity, evidence)
                    results.append(evidence)
                    continue
                if identity in applied:
                    results.append({**evidence, 'status': 'preserved_existing'})
                    continue
                enabled = action['effective_enabled']
                if action.get('application_binding'):
                    from .application_flows import validate_target
                    validate_target(c, action['application_binding'])
                if adapter == 'execution_setting':
                    from management_portal.execution.service_settings import ExecutionSettings
                    owner = ExecutionSettings(_TargetDatabase(connection, 'execution_runtime'))
                    owner.update_unmanaged({action['field']: enabled})
                elif adapter == 'application_admission':
                    if not target_switches.initialize_admission(c, action['application'], enabled):
                        evidence['status'] = 'needs_configuration'
                elif adapter == 'telepus_services':
                    # A release cannot infer target service identities or import
                    # source systemd units. Leave native SetTelepusEnabled usable.
                    evidence['status'] = 'needs_configuration' if action['desired_enabled'] else 'disabled'
                if action.get('event_sources') and evidence['status'] != 'preserved_existing':
                    for event in action['event_sources']:
                        target_switches.initialize_event(c, event, enabled)
                if action['missing_requirements'] and evidence['status'] == 'applied':
                    evidence['status'] = 'needs_configuration'
                if action.get('workflow_binding') and evidence['status'] not in {'preserved_existing'}:
                    bindings = site.setdefault('deployment', {}).setdefault('system_workflow', {})
                    for key, lineage_id in action['workflow_binding'].items():
                        if key in bindings and bindings[key] != lineage_id:
                            raise ValueError('Target workflow binding differs from release default')
                        if key not in bindings:
                            bindings[key] = lineage_id
                            site_changed = True
                installation_receipts.commit(c, identity, evidence)
                results.append(evidence)
            ordinary_events = restore_lineage_events(manifest, connection)
            timer_sources = target_switches.timer_sources(c, results)
            if site_changed:
                site_path.parent.mkdir(parents=True, exist_ok=True)
                site_path.write_text(json.dumps(site, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return {'status': 'initialized', 'features': results, 'work_dispatched': False,
            'lineage_event_initialization': ordinary_events,
            'lineage_timer_required': bool(timer_sources), 'lineage_timer_sources': timer_sources}
