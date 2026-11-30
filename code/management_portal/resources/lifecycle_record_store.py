"""Resource-owned project registration and separate lifecycle journals.

Each contract has its own table. Journals retain original actors, cursors and
unknown history; they are not recomputed from the current identity.
"""
TABLES = {
    'project_registry': 'project_registration_records',
    'project_deletions': 'project_deletion_records',
    'retired_resource_creations': 'retired_creation_records',
    'project_instance_history': 'project_instance_history_records',
    'knowledge_moves': 'knowledge_move_records',
    'domain_tombstone_quarantines': 'domain_quarantine_records',
}
KINDS = tuple(TABLES)
PRIVATE_KINDS = frozenset(KINDS) - {'project_registry'}


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Resource lifecycle record must be an object')


def initialize(connection, schema):
    for kind in TABLES:
        initialize_collection(connection, schema, kind)


def initialize_collection(connection, schema, kind):
    """Install one owned table in the explicit per-collection transfer window."""
    table = TABLES[kind]
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{table} (
        collection TEXT NOT NULL CHECK(collection='{kind}'),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id))""")
    connection.execute(f'CREATE INDEX IF NOT EXISTS {table}_revision_idx ON {s}.{table}(revision)')


def import_restored(connection, schema):
    """Offline import only, preserving each original JSON and revision."""
    from .registry_import import import_registrations
    initialize(connection, schema)
    return sum(import_registrations(connection,schema,table,[kind],
        'Restored Resource lifecycle facts disagree') for kind,table in sorted(TABLES.items()))
