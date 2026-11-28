"""One-time Tool selection cutover, before Society starts submission workers.

The ledger fixes the source/actor/payload across Resource commits and Society
rollbacks. It is migration evidence, never a second runtime capability source.
External release orchestration must stop old writers; HUP alone is insufficient.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from management_common.json_columns import json_value
from management_portal.execution.tool_migration_preflight import ALWAYS, has_legacy_selections


class ToolMigrationBlocked(RuntimeError):
    def __init__(self, reason, **details):
        self.details = {'reason': reason, **details}
        super().__init__('Tool selection migration blocked: ' + json.dumps(self.details, sort_keys=True))


def _database():
    from .lineage_aggregate import lineage_catalog_store
    return lineage_catalog_store().state_store.database


def _rows(connection, *, lock=False):
    return connection.execute('SELECT c.resident_id,c.execution_settings_json FROM resident_execution_configuration c '
        'JOIN residents r USING(resident_id) WHERE r.deleted_at IS NULL ORDER BY c.resident_id'
        + (' FOR UPDATE OF r,c' if lock else '')).fetchall()


def _settings(rows):
    return {row['resident_id']: json_value(row['execution_settings_json']) for row in rows}


def _jobs(connection, *, observation=None):
    from .resident_execution_storage import TERMINAL, pending, unpack
    blocked = []
    for row in connection.execute('SELECT * FROM resident_execution_work ORDER BY resident_id').fetchall():
        job = unpack(row)
        terminal = job.get('outcome') in TERMINAL or bool(job.get('finished_at'))
        recoverable = (not terminal or job.get('operation') == 'context_fork_create'
                       or bool(job.get('pending_active_turn_settings')))
        if recoverable and pending(job) and observation is not None:
            observation['checked_recoverable'] += 1
        if recoverable and pending(job) and has_legacy_selections(job):
            blocked.append({'kind': 'resident_job', 'resident_id': row['resident_id'],
                            'execution_id': row['execution_id'], 'reason': 'legacy_tool_selection'})
    return blocked


def check(database=None):
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from management_common.portal_database import portal_database
    from management_portal.execution.tool_migration_preflight import check as execution_check
    database = database or portal_database(schema='lineage')
    # Public release preflight must not initialize or upgrade an old store.
    with psycopg.connect(database.dsn, row_factory=dict_row) as connection:
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        table = sql.Identifier(database.schema, 'resident_execution_work')
        present = connection.execute('SELECT to_regclass(%s) AS relation', (table.as_string(connection),)).fetchone()['relation']
        connection.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(database.schema)))
        observation = {'table_present': bool(present), 'checked_recoverable': 0}
        blocked = _jobs(connection, observation=observation) if present else []
    executions = execution_check()
    blocked.extend(executions['blockers'])
    return {'blocked_count': len(blocked), 'blockers': blocked, 'resident_jobs': observation,
            'executions': {key: executions[key] for key in ('table_present', 'checked_nonterminal') if key in executions}}


def _require_clear(report):
    if report['blocked_count']:
        raise ToolMigrationBlocked('inflight_legacy_selections', blockers=report['blockers'])


def _config(settings):
    value = settings.get('capability_config', {})
    if not isinstance(value, dict) or set(value) - {'schema', 'tools', 'skills', 'mcp'}:
        raise ToolMigrationBlocked('invalid_saved_capability_config')
    for group in ('tools', 'skills', 'mcp'):
        if not isinstance(value.get(group, []), list):
            raise ToolMigrationBlocked('invalid_saved_capability_config')
    return value


def _sources(settings):
    sources = {}
    for rid, value in settings.items():
        for item in _config(value).get('mcp', []):
            if not isinstance(item, dict) or set(item) - {'ref', 'enabled', 'required', 'tools'}:
                raise ToolMigrationBlocked('invalid_saved_mcp_selection', resident_id=rid)
            ref = item.get('ref')
            if not isinstance(ref, str) or not ref.strip():
                raise ToolMigrationBlocked('invalid_saved_mcp_reference', resident_id=rid)
            sources.setdefault(ref.strip(), set()).add(rid)
    return sources


def _payload(ref, actor, resources):
    from management_portal import permission_system
    from management_portal.tool_mounts import validate_mcp_connection
    # These projections call Society RPC and cannot be read before this server
    # begins serving. File addresses use the independent Resource file owner.
    root, _, suffix = ref.partition('/')
    if root.startswith(('resident_', 'lineage_', 'family_')) and not suffix.startswith('file/'):
        raise ToolMigrationBlocked('source_requires_society_projection', source_ref=ref)
    if not permission_system.allows(actor, 'ReadResource', {'address': ref}):
        raise PermissionError('Resident cannot read the MCP migration source')
    raw, _, _ = resources.read_content(ref, actor=actor, max_bytes=1024 * 1024)
    connection = validate_mcp_connection(json.loads(raw.decode('utf-8')))
    return {'title': 'MCP ' + ref, 'description': 'MCP server copied from ' + ref,
            'usage': '选择需要使用的 capabilities；连接由 MCP 挂载适配器建立。',
            'mount': {'type': 'mcp', 'connection': connection}}


def _prepare_ledger(database, sources, resources):
    # Recheck every consuming Resident, even when another consumer has access.
    payloads = {}
    for ref, residents in sorted(sources.items()):
        for rid in sorted(residents):
            payload = _payload(ref, rid, resources)
            if ref in payloads and payloads[ref] != payload:
                raise ToolMigrationBlocked('source_changed_during_read', source_ref=ref)
            payloads[ref] = payload

    def write(connection):
        connection.execute('CREATE TABLE IF NOT EXISTS resident_tool_migration_sources ('
                           'source_ref TEXT PRIMARY KEY,actor TEXT NOT NULL,payload_json JSONB NOT NULL,tool_id TEXT)')
        prepared = {}
        for ref, payload in payloads.items():
            connection.execute('INSERT INTO resident_tool_migration_sources(source_ref,actor,payload_json) VALUES (%s,%s,%s) '
                               'ON CONFLICT(source_ref) DO NOTHING', (ref, min(sources[ref]), json.dumps(payload)))
            row = connection.execute('SELECT * FROM resident_tool_migration_sources WHERE source_ref=%s FOR UPDATE', (ref,)).fetchone()
            if json_value(row['payload_json']) != payload:
                raise ToolMigrationBlocked('source_changed_since_prepare', source_ref=ref)
            prepared[ref] = dict(row)
        return prepared
    return database.write(write)


def rewrite(settings, builtin, migrated):
    from management_portal.execution.resident_capability_settings import normalize_capability_config
    result = deepcopy(settings)
    if 'capability_config' not in result:
        return result
    config = _config(result)
    tools = []
    always_id = builtin['portal:hatg_instruction']['resource_id']
    for entry in config.get('tools', []):
        item = deepcopy(entry)
        if not isinstance(item, dict) or not isinstance(item.get('ref'), str):
            raise ToolMigrationBlocked('invalid_saved_tool_selection')
        ref = item['ref'].strip()
        if ref in ALWAYS or ref == always_id:
            continue
        if ref.startswith('application:'):
            key = 'portal:' + ref.split(':', 1)[1]
            if key not in builtin:
                raise ToolMigrationBlocked('application_tool_not_registered', tool_key=key)
            item['ref'] = builtin[key]['resource_id']
        tools.append(item)
    for entry in config.get('mcp', []):
        item = {key: value for key, value in entry.items() if key not in {'ref', 'tools'}}
        item.update(ref=migrated[entry['ref'].strip()], capabilities=entry.get('tools', []))
        tools.append(item)
    result['capability_config'] = normalize_capability_config({'tools': tools, 'skills': config.get('skills', [])})
    return result


def migrate(database=None, resources=None):
    database = database or _database()
    key = int.from_bytes(hashlib.sha256((database.schema + ':resident-tool-migration').encode()).digest()[:8], 'big', signed=True)
    with database.advisory_lock(key, blocking=False) as acquired:
        if not acquired:
            raise ToolMigrationBlocked('another_migration_running')
        return _migrate(database, resources)


def _migrate(database, resources):
    from management_portal.resources import get_resource_service
    from management_portal.resources.providers.tool import ensure_portal_tools
    resources = resources or get_resource_service()
    _require_clear(check(database))
    with database.read_current() as connection:
        before = _settings(_rows(connection))
    sources = _sources(before)
    builtin = ensure_portal_tools()
    # Validate canonical structure before any Resource registration side effect.
    placeholders = {ref: 'tool_' + hashlib.sha256(ref.encode()).hexdigest()[:12] for ref in sources}
    for settings in before.values():
        rewrite(settings, builtin, placeholders)
    prepared = _prepare_ledger(database, sources, resources) if sources else {}
    migrated = {}
    for ref, row in prepared.items():
        actor = row['actor']
        if actor not in before:
            raise ToolMigrationBlocked('original_creator_not_active', source_ref=ref)
        # The frozen creator must still have access, including after a failed
        # migration or a change to the active set. Never substitute an actor.
        if _payload(ref, actor, resources) != json_value(row['payload_json']):
            raise ToolMigrationBlocked('source_changed_since_prepare', source_ref=ref)
        if row['tool_id']:
            record = resources.get(row['tool_id'], actor=actor)
        else:
            from management_portal import permission_system
            if not permission_system.allows(actor, 'RegisterResource', {'resource_type': 'tool', 'fields': json_value(row['payload_json'])}):
                raise PermissionError('Resident cannot register the migrated Tool')
            record = resources.register('tool', json_value(row['payload_json']), actor=actor,
                operation_id='resident-tool-migration:' + hashlib.sha256(ref.encode()).hexdigest())
            def save(connection):
                connection.execute('UPDATE resident_tool_migration_sources SET tool_id=%s WHERE source_ref=%s',
                                   (record['resource_id'], ref))
            database.write(save)
        migrated[ref] = record['resource_id']

    def commit(connection):
        # Block inserts as well as row edits during the final complete rewrite.
        connection.execute('LOCK TABLE residents,resident_execution_configuration,resident_execution_work IN SHARE ROW EXCLUSIVE MODE')
        if _settings(_rows(connection, lock=True)) != before:
            raise ToolMigrationBlocked('resident_settings_changed')
        blockers = _jobs(connection)
        _require_clear({'blocked_count': len(blockers), 'blockers': blockers})
        from management_portal.execution.tool_migration_preflight import check as execution_check
        _require_clear(execution_check())
        changed = 0
        results = []
        for rid, settings in before.items():
            updated = rewrite(settings, builtin, migrated)
            results.append({'resident_id': rid, 'status': 'updated' if updated != settings else 'unchanged'})
            if updated != settings:
                connection.execute('UPDATE resident_execution_configuration SET execution_settings_json=%s WHERE resident_id=%s',
                                   (json.dumps(updated, ensure_ascii=False), rid))
                changed += 1
        return {'updated_residents': changed, 'mcp_tools': migrated, 'results': results}
    return database.write(commit)
