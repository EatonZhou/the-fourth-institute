"""Resource-owned last accepted live events; never editable discovery metadata.

Keep original producer documents, including extension values and format labels.
The projection boundary owns provenance and validation; transfer does not
normalize historical payloads.
"""

from .discovery_store import validate_fields
from .registry_import import RegistrationRecords

TABLE = 'domain_live_records'
KINDS = ('domain_live_sources',)


def validate(document):
    if not isinstance(document, dict):
        raise ValueError("Live event record must be an object")
    validate_fields(document)


_records = RegistrationRecords(
    dict.fromkeys(KINDS, TABLE), "", frozenset(), "Restored live event authorities disagree",
)
initialize = _records.initialize
import_restored = _records.restore
