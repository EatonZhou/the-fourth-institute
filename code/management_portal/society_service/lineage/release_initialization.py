"""Offline native switches on an explicit installer-owned target connection.

The native owner defines bindings and checkpoint transitions. This adapter only
validates target definitions, merges binding keys and persists/readbacks using
the caller's transaction. It never resolves an ambient database or site.
"""
from copy import deepcopy
import json

from psycopg import sql

from management_portal.society_service.shared.portal_feature_switches import installation_mapping, mapping_contract
from management_portal.society_service.graph.runtime import update_pause_checkpoint


def _object(value):
    value = json.loads(value) if isinstance(value, str) else value
    if not isinstance(value, dict):
        raise ValueError('Native checkpoint/configuration must be an object')
    return value


def _storage(kind):
    if kind == 'event_source':
        return 'event_sources'
    if kind == 'effect':
        return 'component_states'
    raise ValueError('Unsupported native switch component kind')


def _read(cursor, binding, component):
    row = cursor.execute(
        "SELECT payload FROM society.lineage_program_work WHERE lineage_id=%s "
        "AND collection=%s AND key=%s AND secondary='' FOR UPDATE",
        (binding['lineage_id'], _storage(component['kind']), component['id']),
    ).fetchone()
    if row is None:
        return None
    checkpoint = _object(row['payload'])
    if 'paused' in checkpoint and type(checkpoint['paused']) is not bool:
        raise ValueError('Native checkpoint paused must be boolean')
    return checkpoint



def write_checkpoint(cursor, lineage_id, kind, component_id, checkpoint):
    cursor.execute(
        "INSERT INTO society.lineage_program_work(lineage_id,collection,key,secondary,position,payload) "
        "VALUES (%s,%s,%s,'',0,%s) ON CONFLICT(lineage_id,collection,key,secondary) "
        "DO UPDATE SET payload=excluded.payload",
        (lineage_id, _storage(kind), component_id, json.dumps(checkpoint)),
    )


def plan(action, cursor, site, *, preserve=False):
    """Validate the entire binding and read all states before any writes."""
    if action['effective_enabled'] and action.get('missing_requirements'):
        raise ValueError('Unready native switch cannot initialize enabled')
    name = action['id']
    contract = mapping_contract(name)
    section = contract['site_section'][1]
    deployment = site.get('deployment', {})
    if not isinstance(deployment, dict):
        raise ValueError('Target deployment configuration must be an object')
    existing = deployment.get(section, {})
    if not isinstance(existing, dict):
        raise ValueError('Target switch configuration must be an object')
    fields = ('lineage_id', contract['components_field'])
    has_local_binding = any(key in existing for key in fields)
    keep = preserve
    config = site if keep else action.get('site_config')
    if not isinstance(config, dict):
        raise ValueError('Native switch action requires its minimal site_config')
    # Read only the target definitions. No source selection or runtime is used.
    rows = {('society', table): cursor.execute(sql.SQL('SELECT * FROM society.{}')
                                             .format(sql.Identifier(table))).fetchall()
            for table in ('lineages', 'lineage_nodes', 'lineage_components')}
    selected = [r['lineage_id'] for r in rows[('society', 'lineages')]]
    mapping = installation_mapping(name, site_config=config, selected_lineage_ids=selected, definition_rows=rows)
    result = {'status': 'preserved_existing' if keep else 'applied', 'binding': mapping['binding'],
              'diagnostics': list(mapping['diagnostics']), 'states': [], 'site_fragment': None}
    if mapping['readiness'] == 'conflict':
        raise ValueError('Target native binding conflict: ' + json.dumps(mapping['diagnostics']))
    if mapping['readiness'] != 'ready':
        result['status'] = 'needs_configuration'
        return result
    binding = mapping['binding']
    if keep:
        if action.get('binding') != binding:
            result['diagnostics'].append({'code': 'preserved_target_binding',
                                          'message': 'Incoming binding differs; existing target mapping wins'})
    else:
        if action.get('binding') != binding or action.get('site_config') != mapping['site_config']:
            raise ValueError('Manifest native binding differs from its minimal configuration')
        if has_local_binding:
            for key in fields:
                if key in existing and existing[key] != mapping['site_config']['deployment'][section][key]:
                    raise ValueError('Existing target native binding conflicts with initialization')
            # Do not silently repair a partially configured local binding.
            if any(key not in existing for key in fields):
                result.update(status='needs_configuration', diagnostics=[{'code': 'partial_target_binding'}])
                return result
        result['site_fragment'] = mapping['site_config']
    components = {row['node_id']: row for row in rows[('society', 'lineage_components')]}
    for component in binding['components']:
        checkpoint = _read(cursor, binding, component)
        config = _object(components[component['id']]['config_json'])
        result['states'].append({**component, 'checkpoint': checkpoint, 'config': config})
    if keep and any(s['checkpoint'] is None for s in result['states']):
        result.update(status='needs_configuration', site_fragment=None)
        result['diagnostics'].append({'code': 'missing_target_runtime_state', 'message': 'Existing mapping has incomplete native state'})
    if keep and not has_local_binding:
        result.update(status='needs_configuration', site_fragment=None)
        result['diagnostics'].append({'code': 'missing_target_binding', 'message': 'Existing feature/state has no target mapping; refusing rebinding'})
    return result


def apply(action, prepared, cursor, site):
    """Persist native checkpoints then read actual target values for evidence."""
    evidence = {'status': prepared['status'], 'binding': prepared['binding'],
                'diagnostics': prepared['diagnostics'], 'native_states': []}
    if prepared['status'] == 'needs_configuration':
        return evidence, False
    binding = prepared['binding']
    for component in prepared['states']:
        if prepared['status'] == 'applied':
            checkpoint = deepcopy(component['checkpoint']) if component['checkpoint'] is not None else {'paused': True}
            update_pause_checkpoint(checkpoint, component['kind'], not action['effective_enabled'], component['config'])
            write_checkpoint(cursor, binding['lineage_id'], component['kind'], component['id'], checkpoint)
        actual = _read(cursor, binding, component)
        if actual is None:
            raise ValueError('Native switch readback missing')
        paused = actual.get('paused', False)
        if prepared['status'] == 'applied' and paused != (not action['effective_enabled']):
            raise ValueError('Native switch readback differs from initialization')
        evidence['native_states'].append({'id': component['id'], 'kind': component['kind'], 'paused': paused})
    changed = False
    if prepared['site_fragment']:
        for section, fields in prepared['site_fragment']['deployment'].items():
            target = site.setdefault('deployment', {}).setdefault(section, {})
            for key, value in fields.items():
                if key not in target:
                    target[key] = deepcopy(value)
                    changed = True
    paused = [s['paused'] for s in evidence['native_states']]
    evidence['actual_enabled'] = not all(paused)
    evidence['partial'] = any(paused) and not all(paused)
    evidence['event_sources'] = [{'lineage_id': binding['lineage_id'], 'source_id': s['id']}
                                 for s in evidence['native_states'] if s['kind'] == 'event_source']
    return evidence, changed


def restore_events(cursor, managed, previously_restored, system):
    from .program_runtime import _normalized_event_source
    frozen_states = ({"paused": True}, _normalized_event_source({"paused": True}))
    events = []
    for row in cursor.execute(
            "SELECT n.lineage_id,n.node_id,c.config_json,p.payload AS checkpoint_json FROM society.lineage_nodes n "
            "JOIN society.lineage_components c ON c.node_id=n.node_id "
            "JOIN society.lineage_program_work p ON p.key=n.node_id AND p.lineage_id=n.lineage_id AND p.collection='event_sources' AND p.secondary='' "
            "WHERE n.node_type='event_source' AND n.lineage_id<>%s "
            "FOR UPDATE OF p", (system,)).fetchall():
        config = json.loads(row['config_json']) if isinstance(row['config_json'], str) else row['config_json']
        checkpoint = json.loads(row['checkpoint_json']) if isinstance(row['checkpoint_json'], str) else row['checkpoint_json']
        # Preserve a later local pause on sources already restored by the installer.
        if ((row['lineage_id'], row['node_id']) in previously_restored
                or row['node_id'] in managed or checkpoint not in frozen_states
                or not config.get('event_type') or config['event_type'] == 'time.reached'):
            continue
        update_pause_checkpoint(checkpoint, 'event_source', False, config)
        write_checkpoint(cursor, row['lineage_id'], 'event_source', row['node_id'], checkpoint)
        events.append({'lineage_id': row['lineage_id'], 'source_id': row['node_id']})
    return events


def timer_sources(cursor, results):
    """Only ready, effectively open native time sources need the timer owner."""
    sources = []
    for action in results:
        if (not action.get('effective_enabled') or action.get('missing_requirements')
                or action['status'] not in {'applied', 'preserved_existing'}):
            continue
        for event in action.get('event_sources', []):
            row = cursor.execute('SELECT c.config_json,p.payload AS checkpoint_json FROM society.lineage_components c '
                                 "JOIN society.lineage_program_work p ON p.key=c.node_id AND p.collection='event_sources' AND p.secondary='' "
                                 'WHERE c.node_id=%s AND p.lineage_id=%s',
                                 (event['source_id'], event['lineage_id'])).fetchone()
            if not row:
                continue
            config = json.loads(row['config_json']) if isinstance(row['config_json'], str) else row['config_json']
            checkpoint = json.loads(row['checkpoint_json']) if isinstance(row['checkpoint_json'], str) else row['checkpoint_json']
            if config.get('event_type') == 'time.reached' and not checkpoint.get('paused', False):
                item = {'feature_id': action['id'], **event}
                if item not in sources:
                    sources.append(item)
    return sources




def initialize_admission(cursor, application, enabled):
    if cursor.execute("SELECT to_regclass('society.application_targets') AS present").fetchone()["present"]:
        return cursor.execute("UPDATE society.application_targets SET admission_paused=%s WHERE application=%s",
                              (not enabled, application)).rowcount == 1
    return False


def initialize_event(cursor, event, enabled):
    definition = cursor.execute('SELECT config_json FROM society.lineage_components WHERE node_id=%s', (event['source_id'],)).fetchone()
    if not definition:
        raise ValueError('Initialization references an absent event source')
    checkpoint = {'paused': True}
    if enabled:
        from management_portal.society_service.graph.runtime import _resume_event_source
        config = definition['config_json']
        _resume_event_source(checkpoint, json.loads(config) if isinstance(config,str) else config)
    write_checkpoint(cursor, event['lineage_id'], 'event_source', event['source_id'], checkpoint)
