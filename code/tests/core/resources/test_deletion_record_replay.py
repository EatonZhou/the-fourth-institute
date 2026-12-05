"""Replaying an irreversible deletion cannot rewrite its original cause or actor."""

import psycopg
import pytest
from psycopg.rows import dict_row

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
            deletions.release_for_reuse(conn, "resident", rid)
        assert deletions.get(conn, "resident", rid) == original


def test_owner_facts_merged_only_in_the_original_transaction(configured):
    from datetime import datetime, timezone
    from psycopg import sql
    from management_common.portal.database import _database_schema

    rid = "p1"
    stamp = datetime(2024, 7, 21, tzinfo=timezone.utc)
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(_database_schema("resource_registry"))))
        deletions.initialize(conn)
        # The first owner may have used a nested transaction.
        with conn.transaction():
            assert deletions.record(conn, "project", rid, cause="first", deleted_by="alice", owner_id="user-1")
        assert not deletions.record(conn, "project", rid, cause="first", deleted_by="bob", title="wrong")
        assert not deletions.get(conn, "project", rid)["title"]
        assert not deletions.record(conn, "project", rid, cause="first", deleted_by="alice",
                                    title="first title", project_id=rid, deleted_at=stamp)
        marker = deletions.get(conn, "project", rid)
        assert (marker["deleted_at"], marker["title"], marker["project_id"], marker["owner_id"]) == (
            stamp, "first title", rid, "user-1")
        conn.commit()
        assert not deletions.record(conn, "project", rid, cause="first", deleted_by="alice", title="replay")
        assert deletions.get(conn, "project", rid) == marker
