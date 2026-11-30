"""Deletion claims share directory storage but retain an independent commit owner.

The explicit cutover moves the original relation, preserving its OID and rows.
A simple writable view keeps the previous release's qualified SQL valid until
all old processes and restore tooling have retired. Startup never migrates data.
"""
import re

from psycopg import sql

from ..portal.database import _database_schema

COLUMNS = ('claim_id', 'location', 'identity', 'parent_identity', 'private_name', 'private_identity', 'finished')
TYPES = ('text', 'text', 'jsonb', 'jsonb', 'text', 'jsonb', 'boolean')


def _relation(connection, schema):
    row = connection.execute('SELECT c.oid,c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace '
                             'WHERE n.nspname=%s AND c.relname=\'claims\'', (schema,)).fetchone()
    return None if row is None else (row[0], row[1])


def _check_table(connection, oid):
    rows = connection.execute('SELECT attname,format_type(atttypid,atttypmod),attnotnull FROM pg_attribute '
                              'WHERE attrelid=%s AND attnum>0 AND NOT attisdropped ORDER BY attnum', (oid,)).fetchall()
    expected = list(zip(COLUMNS, TYPES, (True, True, True, True, True, False, True)))
    if [tuple(r) for r in rows] != expected:
        raise RuntimeError('Deletion claims columns differ from the supported owner contract')
    primary = connection.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid=%s AND contype='p'", (oid,)).fetchall()
    if [r[0] for r in primary] != ['PRIMARY KEY (claim_id)']:
        raise RuntimeError('Deletion claims primary key differs from the owner contract')
    supported = connection.execute('SELECT relowner=current_user::regrole AND relacl IS NULL AND NOT relrowsecurity '
                                   'AND NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid=%s AND attacl IS NOT NULL) '
                                   'FROM pg_class WHERE oid=%s', (oid, oid)).fetchone()[0]
    if not supported:
        raise RuntimeError('Custom claims privileges/RLS require their own migration; no implicit privilege changes')


def _check_alias(connection, oid, target):
    definition = connection.execute('SELECT pg_get_viewdef(%s,true)', (oid,)).fetchone()[0]
    expected = 'SELECT ' + ', '.join('claims.' + c for c in COLUMNS) + f' FROM {target}.claims;'
    normalize = lambda value: re.sub(r'\s+', '', value.replace('"', '').replace('claims.', ''))
    deps = connection.execute("SELECT DISTINCT d.refobjid FROM pg_rewrite r JOIN pg_depend d ON d.objid=r.oid "
                              "AND d.classid='pg_rewrite'::regclass AND d.refclassid='pg_class'::regclass "
                              "WHERE r.ev_class=%s AND d.refobjid<>%s", (oid,oid)).fetchall()
    extra = connection.execute("SELECT EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=%s AND NOT tgisinternal) "
                               "OR EXISTS(SELECT 1 FROM pg_rewrite WHERE ev_class=%s AND rulename<>'_RETURN')", (oid,oid)).fetchone()[0]
    if (normalize(definition) not in (normalize(expected), normalize(expected.replace(target+'.','')))
            or [r[0] for r in deps] != [_relation(connection,target)[0]] or extra):
        raise RuntimeError('The legacy claims view is not the supported direct alias')


def inspect_claims(connection, legacy_schema, target_schema):
    old, new = _relation(connection, legacy_schema), _relation(connection, target_schema)
    if old and old[1] == 'r' and new is None:
        _check_table(connection, old[0])
        state, oid = 'legacy', old[0]
    elif new and new[1] == 'r' and (old is None or old[1] == 'v'):
        _check_table(connection, new[0])
        if old:
            _check_alias(connection, old[0], target_schema)
        state, oid = ('bridged' if old else 'current'), new[0]
    elif old is None and new is None:
        state, oid = 'fresh', None
    else:
        raise RuntimeError('Conflicting deletion claims relations; no automatic merge or overwrite')
    return {'state': state, 'table_oid': oid, 'legacy_schema': legacy_schema, 'target_schema': target_schema}


def initialize_owned_deletion_schema(connection, schema):
    """Install fresh state or reopen a migrated/raw-restored current database."""
    legacy = _database_schema('directory_deletion')
    if schema == legacy:
        raise RuntimeError('Install deletion claims through the directory_lifecycle owner')
    status = inspect_claims(connection, legacy, schema)
    if status['state'] == 'legacy':
        raise RuntimeError('Migrate the restored/existing deletion claims before starting this release')
    table = sql.Identifier(schema, 'claims')
    connection.execute(sql.SQL('CREATE TABLE IF NOT EXISTS {} (claim_id TEXT PRIMARY KEY, location TEXT NOT NULL, '
                              'identity JSONB NOT NULL, parent_identity JSONB NOT NULL, private_name TEXT NOT NULL, '
                              'private_identity JSONB, finished BOOLEAN NOT NULL DEFAULT FALSE)').format(table))


def merge_claims(connection, legacy_schema, target_schema):
    """Called in one caller-owned transaction; bounded locks, no service stop.

    The migration only changes relation ownership, never performs file effects.
    Do not drop the compatibility view while any old producer/consumer remains.
    """
    connection.execute("SET LOCAL lock_timeout='1s'")
    connection.execute("SET LOCAL statement_timeout='10s'")
    # Match old startup locks before examining state; old startup can safely
    # CREATE TABLE IF NOT EXISTS against the committed compatibility view.
    for key in ('portal:schema:' + legacy_schema, f'"{legacy_schema}".claims:init', 'portal:schema:' + target_schema):
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (key,))
    state = inspect_claims(connection, legacy_schema, target_schema)
    if state['state'] != 'legacy':
        return state
    old = sql.Identifier(legacy_schema, 'claims')
    new = sql.Identifier(target_schema, 'claims')
    connection.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(target_schema)))
    connection.execute(sql.SQL('ALTER TABLE {} SET SCHEMA {}').format(old, sql.Identifier(target_schema)))
    connection.execute(sql.SQL('CREATE VIEW {} WITH (security_invoker=true) AS SELECT {} FROM {}').format(
        old, sql.SQL(',').join(map(sql.Identifier, COLUMNS)), new))
    return inspect_claims(connection, legacy_schema, target_schema)
