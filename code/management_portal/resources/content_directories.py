"""Paper/Knowledge current directory declarations, owned by Resource.

The Resource composition owns the read-only union; these two kinds have
one typed authority. Missing JSON keys differ from explicit null and empty.
Installation creates storage only. Historical conversion is external maintenance.
"""

KINDS = ('paper', 'knowledge')
TABLE = 'content_directory_records'
READ_VIEW = 'current_resource_documents'


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f'''CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection IN ('paper','knowledge')),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id),
        CHECK(document_json - ARRAY['id','directories','directory']::text[] = '{{}}'::jsonb))''')
    connection.execute(f'CREATE INDEX IF NOT EXISTS content_directory_revision_idx ON {s}.{TABLE}(collection,revision)')
    from management_common.directory.dependencies import guard_new_table
    from .registry_directory_records import GUARD_CONDITION
    guard_new_table(connection, table=f'{s}.{TABLE}', kind='resource',
        key="collection || ':' || {row}.document_id",
        watched=['collection', 'document_id', 'document_json'], condition=GUARD_CONDITION)


def validate(document):
    if not isinstance(document, dict) or set(document) - {'id', 'directories', 'directory'}:
        raise ValueError('Unsupported current directory registration fields')


def import_restored(connection, schema):
    from .registry_import import import_registrations
    initialize(connection, schema)
    return import_registrations(connection, schema, TABLE, KINDS, "Restored directory authorities disagree")
