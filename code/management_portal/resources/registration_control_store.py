"""Resource-owned scan suppression and explicit Repo recovery records.

Suppression lifetimes and recovery evidence remain separate keyed facts.
"""

TABLE = 'registration_control_records'
KINDS = ('auto_registration_ignore','repo_registration_recoveries')


def validate(document):
    if not isinstance(document, dict):
        raise ValueError("Registration control record must be an object")


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection IN ('auto_registration_ignore','repo_registration_recoveries')),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id))""")
    connection.execute(
        f"CREATE INDEX IF NOT EXISTS registration_control_records_revision_idx ON {s}.{TABLE}(revision)"
    )


def import_restored(connection, schema):
    """Offline target install; exact duplicate copies only, never live repair."""
    from .registry_import import import_registrations

    initialize(connection, schema)
    return import_registrations(
        connection,
        schema,
        TABLE,
        KINDS,
        "Restored registration control facts disagree",
    )
