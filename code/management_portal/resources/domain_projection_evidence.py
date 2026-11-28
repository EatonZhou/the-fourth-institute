"""Evidence issued by the authenticated internal projection boundary."""
import hashlib
import json
from collections.abc import Mapping


def projection_fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


EVIDENCE_COLLECTION = "domain_tombstone_evidence"
EVIDENCE_SCHEMA = "tfi.domain-tombstone-evidence.v2"

# Replay identity is recorded for every accepted deletion. It is not an
# authenticated receipt and cannot establish authorization or provenance.
SOURCE_COLLECTION = "domain_tombstone_sources"
SOURCE_SCHEMA = "tfi.domain-tombstone-source.v2"


def tombstone_source(descriptor):
    return {"schema": SOURCE_SCHEMA, "resource_id": descriptor["resource_id"],
            "deleted_at": descriptor["deleted_at"],
            "source_fingerprint": projection_fingerprint(descriptor)}


def same_descriptor(left, right):
    """Exact accepted event identity; no required format label."""
    return (isinstance(left, Mapping) and isinstance(right, Mapping)
            and isinstance(left.get("resource_id"), str) and bool(left["resource_id"])
            and left == right)


def matches_tombstone_source(source, descriptor):
    """Verify current proof fields and the unmodified descriptor fingerprint."""
    if (not isinstance(source, Mapping) or not isinstance(descriptor, Mapping)
            or not all(isinstance(descriptor.get(key), str) and descriptor[key]
                       for key in ("resource_id", "deleted_at"))):
        return False
    expected = tombstone_source(descriptor)
    return ({key: value for key, value in source.items() if key != "schema"}
            == {key: value for key, value in expected.items() if key != "schema"})


def historical_tombstone_retry(source, receipt, descriptor):
    """Require exact source evidence and authenticated Society provenance."""
    return (matches_tombstone_source(source, descriptor) and isinstance(receipt, Mapping)
            and receipt.get("domain_identity") == "society-service"
            and same_descriptor(receipt.get("incoming_descriptor"), descriptor))
