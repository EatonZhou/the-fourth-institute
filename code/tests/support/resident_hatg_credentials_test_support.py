"""Shared test fixtures for resident hatg credentials."""

from __future__ import annotations


RESIDENT_ID = "resident_aaaaaaaaaaaa"


LINEAGE_ID = "lineage_bbbbbbbbbbbb"


def _deleted_record(store, resident_id=RESIDENT_ID):
    from tests.support.canonical_domain_fixture import canonical_projection

    canonical_projection(resident_id, lineage_id=LINEAGE_ID)
    record = {**store.resident_record(resident_id), "deleted_at": "2026-11-01T00:00:00Z"}
    store.remove_residents([record])
    revision = store.enqueue_resident_resource_projection(resident_id, record)
    return record, revision
