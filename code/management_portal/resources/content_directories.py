"""Paper/Knowledge current directory declarations, owned by Resource.

The Resource composition owns the read-only union; these two kinds have
one typed authority. Missing JSON keys differ from explicit null and empty.
Installation creates storage only. Historical conversion is external maintenance.
"""

KINDS = ('paper', 'knowledge')
TABLE = 'content_directory_records'
READ_VIEW = 'current_resource_documents'


# A Knowledge package keeps the filename selected by a controlled rename.
_FIELDS = {"id", "directories", "directory"}
_SHAPE = """document_json - ARRAY['id','directories','directory','primary_file']::text[] = '{}'::jsonb
    AND (NOT document_json ? 'primary_file'
         OR (collection = 'knowledge' AND jsonb_typeof(document_json->'primary_file') = 'string'))"""
_LEGACY_CHECK = 'content_directory_records_document_json_check1'
_LEGACY_EXPRESSION = "((document_json - ARRAY['id'::text, 'directories'::text, 'directory'::text]) = '{}'::jsonb)"


def upgrade_shape(connection, schema):
    """Widen only the original owner check, within the schema install transaction."""
    from psycopg import sql
    table = sql.Identifier(schema, TABLE)
    row = connection.execute(
        "SELECT pg_get_expr(conbin, conrelid) FROM pg_constraint "
        "WHERE conrelid=to_regclass(%s) AND conname=%s AND contype='c'",
        (table.as_string(), _LEGACY_CHECK),
    ).fetchone()
    if row is None:
        return
    if row[0] != _LEGACY_EXPRESSION:
        raise RuntimeError("Unexpected Resource directory document constraint")
    connection.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}, "
                               "ADD CONSTRAINT content_directory_shape CHECK ({})").format(
        table, sql.Identifier(_LEGACY_CHECK), sql.SQL(_SHAPE)))


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f'''CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection IN ('paper','knowledge')),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id),
        CONSTRAINT content_directory_shape CHECK ({_SHAPE}))''')
    upgrade_shape(connection, schema)
    connection.execute(f'CREATE INDEX IF NOT EXISTS content_directory_revision_idx ON {s}.{TABLE}(collection,revision)')
    from management_common.directory.dependencies import guard_new_table
    from .registry_directory_records import GUARD_CONDITION
    guard_new_table(connection, table=f'{s}.{TABLE}', kind='resource',
        key="collection || ':' || {row}.document_id",
        watched=['collection', 'document_id', 'document_json'], condition=GUARD_CONDITION)


def validate(document, *, collection=None):
    """Legacy callers validate the common shape. Knowledge opts into its primary field."""
    fields = _FIELDS | {'primary_file'} if collection == 'knowledge' else _FIELDS
    if not isinstance(document, dict) or set(document) - fields:
        raise ValueError('Unsupported current directory registration fields')
    if 'primary_file' in document and not isinstance(document['primary_file'], str):
        raise ValueError('Knowledge primary_file must be a filename string')


def import_restored(connection, schema):
    from .registry_import import import_registrations
    initialize(connection, schema)
    return import_registrations(connection, schema, TABLE, KINDS, "Restored directory authorities disagree")
