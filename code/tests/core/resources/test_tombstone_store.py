"""Replaying an irreversible deletion cannot rewrite its original cause or actor."""

import psycopg
import pytest
from psycopg.rows import dict_row

from management_common.state import deletions
from scripts.migrations import state_cutover_resource as cutover
from tests.support.feature_storage_installation_support import configured, runtime


def test_original_deletion_record_survives_retries_and_cannot_be_reused(configured):
    rid = "resident_123456abcdef"
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
        assert deletions.record(
            conn,
            "resident",
            rid,
            deleted_by="owner",
            cause="original",
            title="Original",
        )
        original = deletions.get(conn, "resident", rid)
        assert not deletions.record(
            conn,
            "resident",
            rid,
            deleted_by="other",
            cause="later",
            title="Replacement",
        )
        with pytest.raises(ValueError, match="does not permit identity reuse"):
            deletions.reuse(conn, "resident", rid)
        cutover.migrate(conn)
        assert deletions.get(conn, "resident", rid) == original
