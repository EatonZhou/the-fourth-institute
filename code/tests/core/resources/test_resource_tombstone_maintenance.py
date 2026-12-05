"""Legacy evidence cannot create a deletion or consume another kind's marker."""

import psycopg
from psycopg.rows import dict_row
import pytest

from management_common.state import deletions
from scripts.migrations import state_cutover_resource as cutover
from tests.support.feature_storage_installation_support import configured, runtime


@pytest.mark.parametrize(
    "name", ["domain_tombstone_records", "domain_quarantine_records"]
)
def test_unmapped_evidence_rolls_back_until_exact_owner_deletion_exists(
    configured, name
):
    rid = "resident_0123456789ab"
    source = cutover.rel("resource_registry", name)
    with psycopg.connect(configured.database_url, row_factory=dict_row) as conn:
        cutover.prepare_deletions(conn)
        conn.execute(f"CREATE TABLE {source}(document_id text, document_json jsonb)")
        conn.execute(
            f"INSERT INTO {source} VALUES (%s, '{{\"old_proof\":true}}')", (rid,)
        )
        deletions.record(
            conn, "project", rid, cause="other-kind", deleted_by="administrator"
        )
        conn.commit()
        with pytest.raises(ValueError, match="Unmapped historical"), conn.transaction():
            cutover.migrate(conn)
        assert conn.execute(f"SELECT document_json FROM {source}").fetchone()[
            "document_json"
        ] == {"old_proof": True}
        assert deletions.get(conn, "resident", rid) is None
        deletions.record(
            conn, "resident", rid, cause="original", deleted_by="original-deleter"
        )
        cutover.migrate(conn)
        assert (
            conn.execute("SELECT to_regclass(%s) AS r", (source,)).fetchone()["r"]
            is None
        )
        assert deletions.get(conn, "resident", rid)["deleted_by"] == "original-deleter"
        assert deletions.get(conn, "project", rid)["cause"] == "other-kind"
