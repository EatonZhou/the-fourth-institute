"""Resource-owned deletion replay memos and authenticated projection receipts.

Keep original producer documents, including extension values and format labels.
The projection boundary owns provenance and validation; transfer does not
normalize historical payloads.
"""

from .domain_projection_evidence import EVIDENCE_COLLECTION, SOURCE_COLLECTION

TABLE = "domain_tombstone_records"
KINDS = (EVIDENCE_COLLECTION, SOURCE_COLLECTION)


def validate(document):
    if not isinstance(document, dict):
        raise ValueError("Tombstone bookkeeping record must be an object")


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection IN ('domain_tombstone_evidence','domain_tombstone_sources')),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id))""")
    connection.execute(
        f"CREATE INDEX IF NOT EXISTS domain_tombstone_records_revision_idx ON {s}.{TABLE}(revision)"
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
        "Restored tombstone bookkeeping authorities disagree",
    )
