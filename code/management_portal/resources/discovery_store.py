"""Resource-owned editable discovery descriptors, not Society identities.

Keep original producer documents, including extension values and format labels.
CollaborationDescriptorStore owns the public field contract; transfer does not
normalize historical payloads.
"""

TABLE = "discovery_descriptors"
KINDS = ("family", "lineage", "resident")


def validate_fields(document):
    forbidden = {"status", "deleted_at"}
    attrs = document.get("attributes") or {}
    if not isinstance(attrs, dict):
        raise ValueError("Collaboration descriptor attributes must be an object")
    if forbidden.intersection(document) or forbidden.intersection(attrs):
        raise ValueError("Collaboration descriptors cannot carry status or deleted_at")


def validate(document):
    if not isinstance(document, dict):
        raise ValueError("Discovery descriptor must be an object")
    validate_fields(document)


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection IN ('family','lineage','resident')),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id))""")
    connection.execute(
        f"CREATE INDEX IF NOT EXISTS discovery_descriptors_revision_idx ON {s}.{TABLE}(revision)"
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
        "Restored discovery descriptor authorities disagree",
    )
