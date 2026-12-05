"""Offline discovery cutover against installed owner schemas in a disposable database."""
import pytest
from psycopg import errors, sql

from management_common.directory.dependencies import prepare_write
from management_common.portal.database import portal_database
from management_common.state import changes
from scripts.migrate_resident_discovery import migrate
from tests.support.resident_context_test_support import A, context


@pytest.mark.isolated_storage_shape
def test_discovery_cutover_preserves_facts_and_installs_five_live_sources(context):
    society = portal_database(schema="society")
    context.sync_catalog()
    saved = context.store.write_work_summary(A, A, {"current_focus": "保留"}, [], {})
    db = context.store.database
    targets = {"residents", "lineages", "lineage_nodes", "families", "family_residents"}
    with society.transaction() as conn:
        for table in targets:
            conn.execute(sql.SQL("DROP TRIGGER {} ON {}").format(
                sql.Identifier("discover_" + table), sql.Identifier(table)))
    with db.transaction() as conn:
        conn.execute("ALTER TABLE residents ADD COLUMN last_checked_at timestamptz")
        conn.execute("CREATE INDEX residents_checked ON residents(active,last_checked_at)")
        conn.execute("""ALTER TABLE work_summaries ADD COLUMN summary_json jsonb DEFAULT '{}'::jsonb""")
        conn.execute("""UPDATE work_summaries SET summary_json='{"current_focus":"unconverted"}'""")

    before = migrate()
    assert before["triggers_before"] == {"discover_" + table: None for table in targets}
    assert before["last_checked_at"] and before["residents_checked"] and before["summary_json"]
    assert before["legacy_summary_rows"] == 1 and before["missing_baseline_rows"] == 0
    with pytest.raises(ValueError, match="owner data maintenance"):
        migrate(apply=True)
    assert migrate() == before
    with db.transaction() as conn:
        conn.execute("UPDATE work_summaries SET summary_json='{}'")
        conn.execute("UPDATE residents SET generation=1 WHERE resident_id=%s", (A,))
    baseline = migrate()
    assert baseline["missing_baseline_rows"] == 1 and baseline["legacy_summary_rows"] == 0
    with pytest.raises(ValueError, match="owner data maintenance"):
        migrate(apply=True)
    assert migrate() == baseline
    with db.transaction() as conn:
        conn.execute("UPDATE residents SET message_fingerprint='fixture-fingerprint' WHERE resident_id=%s", (A,))
        conn.execute("CREATE VIEW polling_dependency AS SELECT last_checked_at FROM residents")
    ready = migrate()
    assert ready["ready"]
    with pytest.raises(errors.DependentObjectsStillExist):
        migrate(apply=True)
    assert migrate() == ready
    with db.transaction() as conn:
        conn.execute("DROP VIEW polling_dependency")
    migrate(apply=True)
    after = migrate()
    assert after["triggers_before"] == {"discover_" + table: "O" for table in targets}
    assert not any(after[k] for k in ("last_checked_at", "residents_checked", "summary_json"))
    migrate(apply=True)
    assert migrate() == after
    assert context.store.work_summary(A) == saved
    assert context.store.resident(A)["message_fingerprint"] == "fixture-fingerprint"

    rid, lid, fid = A, "lineage_cccccccccccc", "fbi_cccccccccccc"
    def commit(statement, args):
        with society.transaction() as conn:
            prepare_write(conn)
            conn.execute(statement, args)

    def head(stream):
        with db.read() as conn:
            return changes.page(conn, stream).head

    def change(stream, key, statement, args, present=True):
        cursor = head(stream)
        commit(statement, args)
        with db.read() as conn:
            items = changes.page(conn, stream, after=cursor).items
        assert [(k, exists) for k, exists, _ in items] == [(key, present)]

    rstream, lstream = "resident-catalog", "lineage-catalog"
    change(lstream, lid, "INSERT INTO lineages(lineage_id,title) VALUES(%s,'before')", (lid,))
    with portal_database(schema="workspace").transaction() as conn:
        prepare_write(conn)
        conn.execute("""INSERT INTO workspaces(workspace_id,path,title,owner_id,created_at,updated_at)
            VALUES ('workspace_cccccccccccc','projects:Fixture/discovery','Discovery',%s,now(),now())""", (rid,))
    change(rstream, rid, """INSERT INTO residents(resident_id,title,owned_workspace_id)
           VALUES(%s,'before','workspace_cccccccccccc')""", (rid,))
    change(rstream, rid, "UPDATE residents SET title='after' WHERE resident_id=%s", (rid,))
    change(lstream, lid, "UPDATE lineages SET description='after' WHERE lineage_id=%s", (lid,))
    previous = head(lstream)
    commit("INSERT INTO lineage_nodes(lineage_id,node_id,node_type) VALUES(%s,%s,'function_block')", (lid, fid))
    commit("UPDATE lineages SET title=title WHERE lineage_id=%s", (lid,))
    assert head(lstream) == previous
    change(lstream, lid, "INSERT INTO lineage_nodes(lineage_id,node_id,node_type) VALUES(%s,%s,'resident')", (lid, rid))
    change(lstream, lid, """INSERT INTO families(family_id,lineage_id,title,goal,resource_id,created_at,updated_at)
           VALUES(%s,%s,'family','','family_cccccccccccc',now(),now())""", (fid, lid))
    change(rstream, rid, "INSERT INTO family_residents(family_id,resident_id,role) VALUES(%s,%s,'member')", (fid, rid))
    change(rstream, rid, "DELETE FROM family_residents WHERE family_id=%s AND resident_id=%s", (fid, rid), False)
    change(lstream, lid, "DELETE FROM lineage_nodes WHERE node_id=%s", (rid,), False)
