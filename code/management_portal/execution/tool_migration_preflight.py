"""Read-only release preflight for requests that would recover old Tool choices.

No execution, checkpoint or historical audit is rewritten by this reader.
Run again with all submission/recovery writers stopped before activating code.
"""
from __future__ import annotations

from management_common.json_columns import json_value

ALWAYS = frozenset({'hatg_instruction', 'application:hatg_instruction', 'portal:hatg_instruction'})
_SNAPSHOT_FIELDS = frozenset({'runtime_options', 'runtime_settings', 'execution_settings',
    'execution_request', 'request', 'checkpoint', 'pending_active_turn_settings',
    'settings', 'turn_settings', 'request_payload'})


def has_legacy_selections(snapshot):
    """Find persisted capability snapshots, never parse prompt/history strings."""
    if isinstance(snapshot, list):
        return any(has_legacy_selections(value) for value in snapshot)
    if not isinstance(snapshot, dict):
        return False
    from .resident_capability_settings import normalize_capability_config
    for key, value in snapshot.items():
        if key == 'capability_config':
            try:
                normalize_capability_config(value)
            except (ValueError, TypeError):
                return True
        elif key in _SNAPSHOT_FIELDS and isinstance(value, (dict, list)) and has_legacy_selections(value):
            return True
    return False


def check(database=None):
    """Execution-owner snapshot: no schema creation, no process or RPC startup."""
    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row
    from management_common.portal_database import portal_database
    from .contracts import TERMINAL_STATUSES

    database = database or portal_database(schema='execution_runtime')
    blocked = []
    checked = 0
    with psycopg.connect(database.dsn, row_factory=dict_row) as connection:
        connection.read_only = True
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        table = sql.Identifier(database.schema, 'executions')
        if connection.execute('SELECT to_regclass(%s) AS relation', (table.as_string(connection),)).fetchone()['relation'] is None:
            return {'blockers': [], 'blocked_count': 0, 'table_present': False, 'checked_nonterminal': 0}
        rows = connection.execute(sql.SQL('SELECT execution_id,status,request_json,checkpoint_json FROM {} '
                                         'WHERE status <> ALL(%s) ORDER BY execution_id').format(table),
                                  (sorted(TERMINAL_STATUSES),))
        for row in rows:
            checked += 1
            snapshots = []
            invalid = None
            for field in ('request_json', 'checkpoint_json'):
                value = row[field]
                # The scheduler historically stores an absent checkpoint as
                # empty TEXT. This is storage decoding, not config versioning.
                if field == 'checkpoint_json' and (value is None or isinstance(value, str) and not value.strip()):
                    value = {}
                try:
                    snapshot = json_value(value)
                    if field == 'checkpoint_json' and snapshot is None:
                        snapshot = {}
                    if not isinstance(snapshot, dict) or (field == 'request_json' and not snapshot):
                        raise ValueError('Snapshot is not an object')
                except (ValueError, TypeError):
                    invalid = field
                    break
                snapshots.append(snapshot)
            if invalid:
                blocked.append({'kind': 'execution_snapshot', 'execution_id': row['execution_id'],
                                'status': row['status'], 'reason': 'invalid_snapshot', 'field': invalid})
            elif any(has_legacy_selections(snapshot) for snapshot in snapshots):
                blocked.append({'kind': 'execution_snapshot', 'execution_id': row['execution_id'],
                                'status': row['status'], 'reason': 'legacy_tool_selection'})
    return {'blockers': blocked, 'blocked_count': len(blocked), 'table_present': True, 'checked_nonterminal': checked}
