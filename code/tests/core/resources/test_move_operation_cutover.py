"""Offline move receipt migration is atomic and can resume after interruption.

:module: platform.core
"""
from types import SimpleNamespace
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


def test_knowledge_content_reads_during_move(relocation, monkeypatch):
    from management_portal.resources import indexed_content, isa
    from management_portal.resources.service import ResourceService
    from management_portal.hatg.contracts import InstructionError
    from management_portal.resources.errors import ResourceVersionConflict
    from tests.support.knowledge_move_test_support import ACTOR, invoke

    source, payload, *_ = relocation
    rid = payload["items"][0]["resource_id"]
    expected = source.read_bytes()

    def authorize(resolved, *, actor):
        if actor != ACTOR:
            raise PermissionError(resolved["address"])

    def resolve(address, *, actor):
        return {"resolved_path": str(source), "target_kind": "knowledge", "filename": source.name,
                "record": {"resource_id": rid, "resource_type": "thinking"}}

    service = ResourceService(access_policy=SimpleNamespace(authorize_read=authorize))

    def register(read):
        service.register_resolver("thinking", resolve, read_content=read, replace=True,
                                  read_content_range=indexed_content.read_knowledge_range)

    register(indexed_content.read_resolved_resource_content)
    monkeypatch.setattr(isa, "_service", lambda: service)
    request = SimpleNamespace(argument={"address": rid}.get, caller=ACTOR)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with knowledge_identity_lock(rid):
            assert pool.submit(isa.read_resource, request).result(timeout=3)["text"] == expected.decode()
            plan = pool.submit(service.open_content, rid, actor=ACTOR).result(timeout=3)
            assert plan["resolved_path"] == "" and plan["content_size"] == len(expected)
            assert pool.submit(service.read_content_range, rid, actor=ACTOR,
                               start=2, end=4).result(timeout=3)[0] == expected[2:5]
    with pytest.raises(PermissionError):
        service.read_content_range(rid, actor="denied", start=0, end=1)

    def move_after_read(*args, **kwargs):
        contents = indexed_content.read_resolved_resource_content(*args, **kwargs)
        assert invoke(payload)["status"] == "completed"
        return contents

    register(move_after_read)
    with pytest.raises(InstructionError) as conflict:
        isa.read_resource(request)
    assert conflict.value.code == "instruction.version_conflict"
    assert conflict.value.retryable
    source.write_bytes(b"reused old name")
    with pytest.raises(ResourceVersionConflict):
        service.resolve(rid, actor=ACTOR)
    with pytest.raises(ResourceVersionConflict):
        service.read_content_range(rid, actor=ACTOR, start=0, end=1)



def test_download_discards_digest_if_knowledge_moves_between_ranges(monkeypatch):
    from management_portal.resources import isa
    from management_portal.resources.errors import ResourceVersionConflict

    before = {"content_size": 4, "content_mtime_ns": 1, "resolved_path": "/old", "registration_revision": 1}
    after = {**before, "resolved_path": "/new", "registration_revision": 2}
    service = SimpleNamespace(resolve=lambda *args, **kw: before,
                              read_content_range=lambda address, start, end, actor: (
                                  b"ab", "text/plain", before if start == 0 else after))
    monkeypatch.setattr(isa, "_service", lambda: service)
    monkeypatch.setattr(isa, "DOWNLOAD_CHUNK_BYTES", 2)
    with pytest.raises(ResourceVersionConflict):
        isa._oversized_read("thinking_0123456789ab", "viewer")
