"""article-owned current and retained records; physical storage shares Resource TX.

The owner preserves unknown JSON and original revisions. Import runs only in an
explicit offline restore transaction. Normal reads never migrate old records.
"""
from management_portal.resources.registry_import import RegistrationRecords, validate_record as validate

TABLES = {'article': 'article_registration_records', 'article_restorations': 'article_restoration_records'}
PRIVATE_KINDS = frozenset(['article_restorations'])

_records = RegistrationRecords(TABLES, 'article', PRIVATE_KINDS, 'Restored article owner facts disagree')
initialize = _records.initialize
restore = _records.restore
excluded_from_release = _records.excluded_from_release
selected_rows = _records.selected_rows


def rename_project(document, old_id, new_id):
    ids = document.get('project_ids')
    if not isinstance(ids, list) or old_id not in ids:
        return document
    return {**document, 'project_ids': [new_id if value == old_id else value for value in ids]}


OWNER = {'tables': TABLES, 'initialize': initialize, 'validate': validate,
         'rename_project': {'article': rename_project}}
