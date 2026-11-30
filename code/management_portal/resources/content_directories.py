"""Paper/Knowledge current directory declarations, owned by Resource.

The public registry read contract is a read-only union; these two kinds have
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
    connection.execute(f'''CREATE OR REPLACE VIEW {s}.{READ_VIEW} AS
        SELECT collection,document_id,revision,document_json FROM {s}.registry_documents
        WHERE collection NOT IN ('paper','knowledge') UNION ALL
        SELECT collection,document_id,revision,document_json FROM {s}.{TABLE}''')
    from management_common.directory.dependencies import guard_new_table
    from .registry_directory_records import GUARD_CONDITION
    guard_new_table(connection, table=f'{s}.{TABLE}', kind='resource',
        key="collection || ':' || {row}.document_id",
        watched=['collection', 'document_id', 'document_json'], condition=GUARD_CONDITION)


def validate(document):
    if not isinstance(document, dict) or set(document) - {'id', 'directories', 'directory'}:
        raise ValueError('Unsupported current directory registration fields')


def put(connection, schema, collection, identity, revision, encoded):
    connection.execute(f'''INSERT INTO {schema}.{TABLE}(collection,document_id,revision,document_json)
        VALUES(%s,%s,%s,%s::jsonb) ON CONFLICT(collection,document_id) DO UPDATE
        SET revision=excluded.revision,document_json=excluded.document_json''',
        (collection,identity,revision,encoded))


def import_restored(connection, schema):
    """Explicit OFFLINE target installation after seed/backup restore.

    Accept matching duplicate representations only. Never invoked by a read,
    runtime storage installation, or online update. The caller rebuilds directory
    dependencies in this same installer transaction before starting services.
    """
    s = '"' + schema.replace('"', '""') + '"'
    initialize(connection, schema)
    for kind in sorted(KINDS):
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (schema+':registry:'+kind,))
    connection.execute(f'LOCK TABLE {s}.registry_documents, {s}.{TABLE} IN SHARE ROW EXCLUSIVE MODE')
    from management_common.directory.dependencies import prepare_write
    prepare_write(connection)
    kinds = (list(KINDS),)
    conflict = connection.execute(f"""
        SELECT 1 FROM {s}.registry_documents source
        JOIN {s}.{TABLE} target USING (collection, document_id)
        WHERE source.collection=ANY(%s) AND (source.revision, source.document_json)
            IS DISTINCT FROM (target.revision, target.document_json)
        LIMIT 1
    """, kinds).fetchone()
    if conflict:
        raise ValueError('Restored directory authorities disagree')
    connection.execute(f"""
        INSERT INTO {s}.{TABLE}(collection, document_id, revision, document_json)
        SELECT collection, document_id, revision, document_json
        FROM {s}.registry_documents WHERE collection=ANY(%s)
        ON CONFLICT (collection, document_id) DO NOTHING
    """, kinds)
    return connection.execute(f'DELETE FROM {s}.registry_documents WHERE collection=ANY(%s)', kinds).rowcount
