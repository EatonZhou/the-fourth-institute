"""Resource-owned editable discovery descriptors, not Society identities.

Keep original producer documents, including extension values and format labels.
CollaborationDescriptorStore owns the public field contract; transfer does not
normalize historical payloads.
"""
from .registry_import import RegistrationRecords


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


_records = RegistrationRecords(
    dict.fromkeys(KINDS, TABLE), "", frozenset(), "Restored discovery descriptor authorities disagree",
)
initialize = _records.initialize
import_restored = _records.restore
