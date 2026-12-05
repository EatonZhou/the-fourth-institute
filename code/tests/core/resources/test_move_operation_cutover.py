"""Offline move receipt migration is atomic and can resume after interruption.

:module: platform.core
"""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from management_portal.resources import knowledge_move_task, registry_store
from management_portal.resources.knowledge_move_locks import knowledge_identity_lock
from management_portal.society_service import move_receipts
from scripts import migrate_move_operations as cutover
from tests.support.knowledge_move_test_support import relocation  # noqa: F401


def test_migration_rollback_copy_and_repeat(relocation, tmp_path):
    from management_portal.society_service.state_store import get_lineage_data_store
    db = registry_store.get_registry_store().database
    society = get_lineage_data_store().database.schema
    ktable = sql.Identifier(db.schema, "knowledge_move_records")
    ltable = sql.Identifier(society, "lineage_move_operations")
    source = tmp_path / "old.md"
    source.write_text("contents")
    original = source.stat()
    plan = {"phase": "committed", "source": str(source), "target": str(tmp_path / "new.md"),
            "source_identity": [original.st_dev, original.st_ino],
            "companion": str(tmp_path / "old"), "target_companion": str(tmp_path / "new"),
            "companion_manifest": None}
    doc = {"operation_id": "op", "key": "key", "projected": False, "request": {"actor": "alice"},
           "plans": [plan]}
    move = {"operation_id": "batch", "source_lineage_id": "a", "target_lineage_id": "b",
            "resident_operation_ids": [], "object_ids": ["item"]}
    with db.transaction() as conn:
        conn.execute(sql.SQL("CREATE TABLE {} (collection text, document_id text, document_json jsonb)").format(ktable))
        conn.execute(sql.SQL("INSERT INTO {} VALUES ('knowledge_moves','key',%s)").format(ktable), (Jsonb(doc),))
        conn.execute(sql.SQL("CREATE TABLE {} (lineage_id text, operation_id text, operation_json jsonb)").format(ltable))
        conn.execute(sql.SQL("INSERT INTO {} VALUES ('wrong','batch',%s)").format(ltable), (Jsonb(move),))
    saved = source.rename(tmp_path / "saved.md")
    source.write_text("contents")
    with pytest.raises(ValueError, match="primary identity changed"), db.transaction() as conn:
        cutover.migrate(conn)
    saved.replace(source)
    with pytest.raises(ValueError, match="lineage batch receipt identity"), db.transaction() as conn:
        cutover.migrate(conn)
    with db.transaction() as conn:
        assert cutover._present(conn, db.schema, "knowledge_move_records")
        assert knowledge_move_task.read(conn, "key") is None
        conn.execute(sql.SQL("UPDATE {} SET lineage_id='b'").format(ltable))
        assert list(cutover.migrate(conn).values()) == [1, 1]
        copied = knowledge_move_task.read(conn, "key")
        primary, companion = copied["plans"][0].pop("owned")
        assert primary["manifest"][0][1:3] == plan["source_identity"]
        assert companion["manifest"] is None
        assert copied == doc
        assert move_receipts.read(conn, "batch") == move
        assert list(cutover.migrate(conn).values()) == [0, 0]


def test_legacy_lock_cleanup_is_scoped_and_repeatable(tmp_path):
    path = tmp_path / "knowledge-moves" / ".resource-locks"
    path.mkdir(parents=True)
    (path / ("a" * 64 + ".lock")).touch()
    assert cutover.clean_lock_files(tmp_path, apply=False) == 1
    invalid = path / "unrelated"
    invalid.touch()
    with pytest.raises(ValueError):
        cutover.clean_lock_files(tmp_path, apply=True)
    invalid.unlink()
    assert cutover.clean_lock_files(tmp_path, apply=True) == 1
    assert cutover.clean_lock_files(tmp_path, apply=True) == 0


def test_content_readers_share_a_lock_and_fence_moves(relocation):
    rid = "thinking_0123456789ab"
    ready = threading.Event()
    def acquire(shared):
        ready.set()
        with knowledge_identity_lock(rid, shared=shared):
            return True
    with ThreadPoolExecutor(max_workers=1) as executor:
        with knowledge_identity_lock(rid, shared=True):
            assert executor.submit(acquire, True).result(timeout=3)
            ready.clear()
            writer = executor.submit(acquire, False)
            assert ready.wait(3)
            with pytest.raises(TimeoutError):
                writer.result(timeout=0.1)
        assert writer.result(timeout=3)
