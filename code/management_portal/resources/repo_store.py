"""Repo current registration authority; opaque fields stay with their producer."""
from management_common.database.identifiers import quote_identifier

from contextlib import nullcontext

from .registry_import import RegistrationRecords

TABLE = 'repo_records'
KINDS = ('repo',)


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Repo registration must be an object')


def rename_project(connection, old_id, new_id, *, apply):
    """Only the current typed Project list, under the ordinary writer lock."""
    from .registry_store import get_registry_store
    store = get_registry_store()
    s = quote_identifier(store.database.schema)
    with (store.writer('repo', connection=connection) if apply else nullcontext(None)) as writer:
        rows = connection.execute(f'''SELECT document_id,document_json FROM {s}.{TABLE}
            WHERE jsonb_typeof(project_ids)='array' AND project_ids ? %s ORDER BY document_id''',(old_id,)).fetchall()
        if writer is not None:
            for row in rows:
                document = dict(row['document_json'])
                document['project_ids'] = [new_id if value == old_id else value for value in document['project_ids']]
                writer.put('repo', row['document_id'], document)
        return [row['document_id'] for row in rows]


_records = RegistrationRecords(
    dict.fromkeys(KINDS, TABLE), "repo", frozenset(), "Restored Repo authorities disagree",
    extra_column_sql="project_ids JSONB GENERATED ALWAYS AS (document_json->'project_ids') STORED,",
)
initialize = _records.initialize
import_restored = _records.restore
