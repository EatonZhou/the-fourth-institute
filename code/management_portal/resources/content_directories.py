"""Paper/Knowledge current directory declarations, owned by Resource.

The Resource composition owns the read-only union; these two kinds have
one typed authority. Missing JSON keys differ from explicit null and empty.
Installation creates storage only. Historical conversion is external maintenance.
"""
from .registry_import import RegistrationRecords


KINDS = ('paper', 'knowledge')
TABLE = 'content_directory_records'


# A Knowledge package keeps the filename selected by a controlled rename.
_FIELDS = {"id", "directories", "directory"}
_SHAPE = """document_json - ARRAY['id','directories','directory','primary_file']::text[] = '{}'::jsonb
    AND (NOT document_json ? 'primary_file'
         OR (collection = 'knowledge' AND jsonb_typeof(document_json->'primary_file') = 'string'))"""


def validate(document, *, collection=None):
    """Legacy callers validate the common shape. Knowledge opts into its primary field."""
    fields = _FIELDS | {'primary_file'} if collection == 'knowledge' else _FIELDS
    if not isinstance(document, dict) or set(document) - fields:
        raise ValueError('Unsupported current directory registration fields')
    if 'primary_file' in document and not isinstance(document['primary_file'], str):
        raise ValueError('Knowledge primary_file must be a filename string')


_records = RegistrationRecords(
    dict.fromkeys(KINDS, TABLE), "knowledge", frozenset(), "Restored directory authorities disagree",
    extra_column_sql=f"CONSTRAINT content_directory_shape CHECK ({_SHAPE}),",
    revision_index=("content_directory_revision_idx", "collection,revision"),
)
initialize = _records.initialize
import_restored = _records.restore
