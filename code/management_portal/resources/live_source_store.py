"""Resource-owned last accepted live events; never editable discovery metadata.

Keep original producer documents, including extension values and format labels.
The projection boundary owns provenance and validation; transfer does not
normalize historical payloads.
"""

from .discovery_store import validate_fields

TABLE = 'domain_live_records'
KINDS = ('domain_live_sources',)


def validate(document):
    if not isinstance(document, dict):
        raise ValueError("Live event record must be an object")
    validate_fields(document)


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection IN ('domain_live_sources')),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id))""")
    connection.execute(
        f"CREATE INDEX IF NOT EXISTS domain_live_records_revision_idx ON {s}.{TABLE}(revision)"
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
        "Restored live event authorities disagree",
    )
