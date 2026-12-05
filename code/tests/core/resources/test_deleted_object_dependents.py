"""Paper and WALL release derived rows through their owner transactions."""
import pytest
from tests.support.feature_storage_installation_support import configured, runtime

from management_common.tasks.schema import task_table


def test_paper_and_wall_cleanup_use_their_owner_transactions(configured):
    from management_common.portal.database import portal_database
    from management_common.tasks import store
    from management_portal.features.paper.declaration import cleanup_deep_reads
    from management_portal.features.wall.declaration import cleanup_references

    store.install()
    objects = [{"kind": "resident", "resource_id": "retired"}]
    paper = portal_database(schema="paper")
    with paper.install_schema() as conn:
        conn.execute("CREATE TABLE deep_read_jobs(job_id text, resident_id text, lineage_id text, paper_id text)")
        conn.execute("INSERT INTO deep_read_jobs VALUES ('job','retired','',''),('other','live','','')")
        store.enqueue(conn, kind="paper-deep-read", task_id="job", payload={}, subject="p")
    with pytest.raises(RuntimeError, match="finish cancellation"):
        cleanup_deep_reads(objects, "cause")
    with paper.transaction() as conn:
        assert store.read_task(conn, "paper-deep-read", "job")["cancel_requested_at"]
        conn.execute(f"UPDATE {task_table()} SET state='cancelled',ended_at=now() WHERE task_id='job'")
    cleanup_deep_reads(objects, "cause")
    cleanup_deep_reads(objects, "cause")
    with paper.read() as conn:
        assert [row["job_id"] for row in conn.execute("SELECT job_id FROM deep_read_jobs")] == ["other"]

    wall = portal_database(schema="portal_wall")
    with wall.install_schema() as conn:
        conn.execute("CREATE TABLE wall_jobs(id text,resident_id text,lineage_id text)")
        conn.execute("INSERT INTO wall_jobs VALUES ('job','retired','live-lineage')")
        conn.execute("CREATE TABLE wall_discussions(resident_id text,lineage_id text,project text)")
        conn.execute("INSERT INTO wall_discussions VALUES ('retired','',''),('live','','')")
    cleanup_references(objects, "cause")
    cleanup_references(objects, "cause")
    with wall.read() as conn:
        assert conn.execute("SELECT resident_id,lineage_id FROM wall_jobs").fetchone()["resident_id"] is None
        assert [row["resident_id"] for row in conn.execute("SELECT resident_id FROM wall_discussions")] == ["live"]
