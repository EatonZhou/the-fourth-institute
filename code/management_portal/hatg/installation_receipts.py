"""Permanent instruction receipts on the explicit offline installation connection."""
from hashlib import sha256

from psycopg import sql
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from . import receipt_schema

SCHEMA = receipt_schema.SERVICE_SCHEMAS['installation']
INSTRUCTION = 'InitializeReleaseFeature'
CALLER = 'offline-installation'


def relation(schema_name):
    return sql.Identifier(schema_name(SCHEMA), receipt_schema.TABLE)


def install(cursor, *, schema_name=str):
    # Install into the target's physical schemas regardless of the calling site's namespace.
    with cursor.connection.cursor(row_factory=tuple_row) as ddl:
        previous = ddl.execute('SHOW search_path').fetchone()[0]
        ddl.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(schema_name(SCHEMA))))
        ddl.execute("SELECT set_config('search_path',%s,true)", (schema_name(SCHEMA),))
        receipt_schema.create_schema(ddl, schema_name=schema_name)
        ddl.execute("SELECT set_config('search_path',%s,true)", (previous,))


def completed(cursor, *, schema_name=str):
    rows = cursor.execute(sql.SQL('SELECT request_key, references_json FROM {} '
                          "WHERE caller=%s AND instruction=%s AND status='committed'").format(relation(schema_name)),
                          (CALLER, INSTRUCTION))
    return {row['request_key']: row['references_json'] for row in rows}


def commit(cursor, key, evidence, *, schema_name=str):
    digest = sha256(key.encode()).hexdigest()
    cursor.execute(sql.SQL('''INSERT INTO {}
        (instruction_id, instruction, scope_kind, scope_id, caller, entry, request_key,
         fingerprint, status, created_at, updated_at, references_json, error_json)
        VALUES (%s,%s,'installation',%s,%s,'installer',%s,%s,'committed',
                now(),now(),%s,'{{}}'::jsonb) ON CONFLICT (instruction_id) DO NOTHING RETURNING 1''').format(relation(schema_name)),
        ('inst_install_' + digest, INSTRUCTION, key, CALLER, key, digest, Jsonb(evidence)))
    if cursor.fetchone() is None:
        saved = cursor.execute(sql.SQL("""SELECT 1 FROM {} WHERE instruction_id=%s AND instruction=%s
            AND scope_kind='installation' AND scope_id=%s AND caller=%s AND entry='installer' AND
            request_key=%s AND fingerprint=%s AND status='committed' AND references_json=%s""").format(relation(schema_name)),
            ('inst_install_' + digest, INSTRUCTION, key, CALLER, key, digest, Jsonb(evidence))).fetchone()
        if saved is None:
            raise ValueError('Installation receipt identity has different evidence')
