"""Schema, validation and restoration of the Repo registration records."""
from .registry_import import RegistrationRecords

TABLE = 'repo_records'
KINDS = ('repo',)


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Repo registration must be an object')


_records = RegistrationRecords(
    dict.fromkeys(KINDS, TABLE), "repo", frozenset(), "Restored Repo authorities disagree",
    extra_column_sql="project_ids JSONB GENERATED ALWAYS AS (document_json->'project_ids') STORED,",
)
initialize = _records.initialize
import_restored = _records.restore
