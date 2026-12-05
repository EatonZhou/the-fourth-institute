"""Replaying an irreversible deletion cannot rewrite its original cause or actor."""

import psycopg
import pytest
from psycopg.rows import dict_row

from management_portal.resources.deleted_identity_boundary import reuse
from management_common.state import deletions
from tests.support.feature_storage_installation_support import configured, runtime


def test_original_deletion_record_survives_retries_and_cannot_be_reused(configured):
    rid = "resident_123456abcdef"
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        from management_common.portal.database import _database_schema
        from psycopg import sql
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(_database_schema("resource_registry"))))
        deletions.initialize(conn)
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
            reuse(conn, "resident", rid)
        assert deletions.get(conn, "resident", rid) == original
