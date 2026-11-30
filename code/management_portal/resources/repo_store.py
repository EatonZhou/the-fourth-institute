"""Repo current registration authority; opaque fields stay with their producer."""
from contextlib import nullcontext

TABLE = 'repo_records'
KINDS = ('repo',)


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Repo registration must be an object')


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f'''CREATE TABLE IF NOT EXISTS {s}.{TABLE} (
        collection TEXT NOT NULL CHECK(collection='repo'), document_id TEXT NOT NULL,
        revision BIGINT NOT NULL, document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        project_ids JSONB GENERATED ALWAYS AS (document_json->'project_ids') STORED,
        PRIMARY KEY(collection,document_id))''')
    connection.execute(f'CREATE INDEX IF NOT EXISTS repo_records_revision_idx ON {s}.{TABLE}(revision)')
    from management_common.directory.dependencies import guard_new_table
    from .registry_directory_records import GUARD_CONDITION
    guard_new_table(connection, table=f'{s}.{TABLE}', kind='resource',
        key="collection || ':' || {row}.document_id", watched=['collection','document_id','document_json'],
        condition=GUARD_CONDITION)


def rename_project(connection, old_id, new_id, *, apply):
    """Only the current typed Project list, under the ordinary writer lock."""
    from .registry_store import get_registry_store
    store = get_registry_store()
    s = '"' + store.database.schema.replace('"','""') + '"'
    with (store.writer('repo', connection=connection) if apply else nullcontext(None)) as writer:
        rows = connection.execute(f'''SELECT document_id,document_json FROM {s}.{TABLE}
            WHERE jsonb_typeof(project_ids)='array' AND project_ids ? %s ORDER BY document_id''',(old_id,)).fetchall()
        if writer is not None:
            for row in rows:
                document = dict(row['document_json'])
                document['project_ids'] = [new_id if value == old_id else value for value in document['project_ids']]
                writer.put('repo', row['document_id'], document)
        return [row['document_id'] for row in rows]


def import_restored(connection, schema):
    """Offline target install only; reject conflicting duplicate authorities."""
    from .registry_import import import_registrations
    initialize(connection, schema)
    return import_registrations(connection, schema, TABLE, KINDS, "Restored Repo authorities disagree")
