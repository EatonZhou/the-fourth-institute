"""home_report-owned current and retained records; physical storage shares Resource TX.

The owner preserves unknown JSON and original revisions. Import runs only in an
explicit offline restore transaction. Normal reads never migrate old records.
"""
from management_portal.resources.registry_import import RegistrationRecords, validate_record as validate

TABLES = {'report': 'report_records', 'report_origin': 'report_origin_records', 'report_explanation': 'report_explanation_records',
          'explanation_media_job': 'explanation_media_jobs'}
PRIVATE_KINDS = frozenset(['report_origin', 'report_explanation', 'explanation_media_job'])

_records = RegistrationRecords(TABLES, 'report', PRIVATE_KINDS, 'Restored home_report owner facts disagree')
initialize = _records.initialize
restore = _records.restore
excluded_from_release = _records.excluded_from_release
selected_rows = _records.selected_rows

OWNER = {'tables': TABLES, 'initialize': initialize, 'validate': validate}
