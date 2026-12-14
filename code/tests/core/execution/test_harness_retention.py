"""
:module: execution.harness
"""
from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
import pytest

from management_common.postgres.database import PostgresDatabase
from management_portal.execution import config
from management_portal.execution.agent_data.data_tables import initialize_agent_data
from management_portal.execution.harness import retention as harness_retention
from management_portal.execution.harness import reference_index
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.agent_data.artifacts import put_artifact
from management_portal.execution.harness.artifacts import HarnessArtifactStore
from management_portal.execution.harness.retention import collect_artifacts
from management_portal.execution.service_settings import RETENTION_DAYS, ExecutionSettings
from tests.support.database_test_support import connect

KEEP = 30 * 86400


def test_retention_keeps_referenced_and_recent_artifacts(tmp_path):
    """Harness artifact 清理只删除过期且无人引用的文件，保留被引用和新近的"""
    root = tmp_path / "harness-artifacts"
    artifacts = HarnessArtifactStore(root)
    handles = {name: artifacts.put(scope="session", value=name).handle
               for name in ("segment", "record", "recent", "orphan")}
    now = time.time()
    for name, handle in handles.items():
        if name != "recent":
            old = now - KEEP - 10
            os.utime(artifacts._artifact_path(handle), (old, old))
    data = AgentDataStore()
    data.put_segment(segment_type="tool", content={"output": handles["segment"]})
    with connect(data.database) as connection:
        put_artifact(connection, operation_id="recall", kind="artifact", agent_id="resident-test",
                      created_at="2026-10-12T00:00:00Z", data={"handle": handles["record"]})
    assert collect_artifacts(data, root, retention=KEEP, now=now).removed == 1
    for name, handle in handles.items():
        assert artifacts._artifact_path(handle).exists() is (name != "orphan")
        assert (artifacts._scope_dir("session") / handle).exists() is (name != "orphan")
    assert artifacts.read(handles["segment"])["handle"] == handles["segment"]


def test_retention_skips_database_when_no_artifact_has_expired(tmp_path):
    """没有过期 artifact 时清理不查询数据库"""
    root = tmp_path / "harness-artifacts"
    artifacts = HarnessArtifactStore(root)
    artifacts.put(scope="session", value="recent")
    assert collect_artifacts(object(), root, retention=KEEP).removed == 0


def test_artifact_reuse_renews_retention(tmp_path):
    """重复写入相同内容的 artifact 会刷新它的保留期"""
    store = HarnessArtifactStore(tmp_path)
    handle = store.put(scope="session", value="same output").handle
    old = time.time() - KEEP - 10
    os.utime(store._artifact_path(handle), (old, old))
    assert store.put(scope="session", value="same output").handle == handle
    assert collect_artifacts(object(), tmp_path, retention=KEEP).removed == 0


@pytest.fixture
def cold_agent_database():
    database = PostgresDatabase(AgentDataStore().database.dsn, schema=f"f4_{uuid4().hex}")
    try:
        with database.install_schema() as connection:
            initialize_agent_data(connection)
            reference_index.install_reference_functions(connection)
        yield database
    finally:
        database.close()
        with reference_index.reference_session(database) as connection:
            connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(database.schema)))


def _old_artifacts(root, *names):
    store = HarnessArtifactStore(root)
    now = time.time()
    handles = {name: store.put(scope="session", value=name).handle for name in names}
    for handle in handles.values():
        old = now - KEEP - 10
        os.utime(store._artifact_path(handle), (old, old))
    return store, now, handles


def _wait_for_index_writer(connection):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        row = connection.execute(
            """SELECT pid FROM pg_stat_progress_create_index
            WHERE relid = 'payloads'::regclass AND command = 'CREATE INDEX CONCURRENTLY'
              AND phase = 'waiting for writers before build'"""
        ).fetchone()
        if row:
            return row["pid"]
        time.sleep(0.02)
    pytest.fail("CREATE INDEX CONCURRENTLY did not reach the writer wait phase")


def test_retention_indexes_build_online_and_retry_cancelled_index(cold_agent_database, tmp_path):
    database = cold_agent_database
    data = SimpleNamespace(database=database)
    store, now, handles = _old_artifacts(tmp_path, "orphan", "old_payload", "old_operation")
    assert collect_artifacts(data, tmp_path, retention=KEEP, now=now).removed == 0

    def build():
        reference_index.build_indexes(database)

    with (
        ThreadPoolExecutor(max_workers=1) as jobs,
        reference_index.reference_session(database) as history,
        reference_index.reference_session(database) as observer,
    ):
        # Existing rows precede the interrupted and retried builders.
        history.execute("INSERT INTO payloads(payload_ref,byte_length,content_type,body,created_at) VALUES (%s,100,'raw',%s,now())",
                        ("old", b"\xff\x00:" + handles["old_payload"].encode() + b"\xff"))
        history.execute(
            """INSERT INTO segments(segment_id,segment_type,started_at,finished_at,status,created_by_actor_ref,performed_by_actor_ref,payload_key,metadata_json,created_by_agent_id,execution_id) VALUES ('before-build','tool',NULL,NULL,'completed',
            'actor','actor',(SELECT payload_key FROM payloads WHERE payload_ref='old'),'{}','agent','')"""
        )
        history.execute("INSERT INTO agent_artifacts(operation_id,kind,agent_id,created_at,extra) VALUES ('old','artifact','agent',now(),%s)",
                        (Jsonb({"nested": ["multiline\n" + handles["old_operation"]]}),))
        with history.transaction():
            history.execute("INSERT INTO payloads(payload_ref,byte_length,content_type,body,created_at) VALUES ('pending',0,'raw','','now')")
            first = jobs.submit(build)
            assert observer.execute("SELECT pg_cancel_backend(%s) AS canceled",
                                    (_wait_for_index_writer(observer),)).fetchone()["canceled"]
            with pytest.raises(psycopg.errors.QueryCanceled):
                first.result(timeout=8)
        assert reference_index.index_states(observer) == {("payloads_harness_handles_gin", "payloads"): False}
        assert collect_artifacts(data, tmp_path, retention=KEEP, now=now).removed == 0

        jobs.submit(build).result(timeout=8)
        observer.execute("DROP INDEX CONCURRENTLY payloads_harness_handles_gin")
        with history.transaction():
            history.execute("INSERT INTO payloads(payload_ref,byte_length,content_type,body,created_at) VALUES ('hold',0,'raw','','now')")
            active = jobs.submit(build)
            builder = _wait_for_index_writer(observer)
            lock_modes = {
                row["mode"] for row in observer.execute(
                    "SELECT mode FROM pg_locks WHERE pid=%s AND relation='payloads'::regclass AND granted",
                    (builder,),
                )
            }
            assert lock_modes == {"ShareUpdateExclusiveLock"}
            print("Concurrent index builder table locks:", sorted(lock_modes))
            observer.execute("SET statement_timeout = '2s'")
            observer.execute("INSERT INTO payloads(payload_ref,byte_length,content_type,body,created_at) VALUES ('online',0,'raw','','now')")
            assert not active.done()
        active.result(timeout=8)
        assert reference_index.indexes_valid(observer)
        observer.execute("SET enable_seqscan = off")
        plan = observer.execute(
            "EXPLAIN (ANALYZE, COSTS OFF) " + reference_index.REFERENCE_QUERY,
            (list(handles.values()),),
        ).fetchall()
        plan_text = "\n".join(row["QUERY PLAN"] for row in plan)
        print(plan_text)
        assert all(name in plan_text for name, _, _ in reference_index.INDEXES)
    assert collect_artifacts(data, tmp_path, retention=KEEP, now=now).removed == 1
    assert not store._artifact_path(handles["orphan"]).exists()
    assert all(store._artifact_path(handles[name]).is_file() for name in ("old_payload", "old_operation"))


def test_retention_rechecks_candidates_and_serializes_writes_through_unlink(tmp_path, monkeypatch):
    data = AgentDataStore()
    store, now, handles = _old_artifacts(
        tmp_path, "operation", "payload", "embedded_operation", "binary_prefix", "binary_suffix", "renewed", "orphan",
    )
    with reference_index.reference_session(data.database) as writer:
        with writer.transaction():
            writer.execute("INSERT INTO payloads(payload_ref,byte_length,content_type,body,created_at) VALUES (%s,100,'raw',%s,now())",
                           ("binary", b"\xff\x00(" + handles["payload"].encode() + b") "
                            + b"x" + handles["binary_prefix"].encode() + b" "
                            + handles["binary_suffix"].encode() + b"0"))
        with writer.transaction():
            writer.execute(
                """INSERT INTO segments(segment_id,segment_type,started_at,finished_at,status,created_by_actor_ref,performed_by_actor_ref,payload_key,metadata_json,created_by_agent_id,execution_id) VALUES ('new-existing','tool',NULL,NULL,'completed',
                'actor','actor',(SELECT payload_key FROM payloads WHERE payload_ref='binary'),'{}','agent','')"""
            )
            writer.execute(
                "INSERT INTO agent_artifacts(operation_id,kind,agent_id,created_at,extra) VALUES ('recent','artifact','agent',now(),%s)",
                (Jsonb({"outputs": [handles["operation"], handles["embedded_operation"] + "0"]}),),
            )
            assert collect_artifacts(data, tmp_path, retention=KEEP, now=now).removed == 0
        writer.execute("SET lock_timeout = '100ms'")
        unlink = Path.unlink
        attempted = []

        def inspect_unlink(path, *args, **kwargs):
            if path == store._artifact_path(handles["orphan"]):
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    writer.execute("UPDATE agent_artifacts SET extra=%s WHERE operation_id='recent'",
                                   (Jsonb(handles["orphan"]),))
                attempted.append(path)
            return unlink(path, *args, **kwargs)

        discover = HarnessArtifactStore.expired_files

        def renew_after_discovery(self, *, before):
            for handle, size in discover(self, before=before):
                if handle == handles["renewed"]:
                    store.put(scope="session", value="renewed")
                yield handle, size

        monkeypatch.setattr(Path, "unlink", inspect_unlink)
        monkeypatch.setattr(HarnessArtifactStore, "expired_files", renew_after_discovery)
        assert collect_artifacts(data, tmp_path, retention=KEEP, now=now).removed == 1
        assert attempted == [store._artifact_path(handles["orphan"])]
    # Historical references may be embedded in prose, binary values, or longer tokens.
    assert {name for name, handle in handles.items() if store._artifact_path(handle).exists()} == (handles.keys() - {"orphan"})


def test_cleanup_follows_the_administrator_retention_period(tmp_path, monkeypatch):
    """35 天的无引用工具产物在 40 天保留期内保留，在 30 天保留期下清除。"""
    aged = time.time() - 35 * 86400
    monkeypatch.setattr(config, "execution_state_root", lambda: tmp_path)
    artifacts = HarnessArtifactStore(tmp_path / "harness-artifacts")
    handle = artifacts.put(scope="session", value="old output").handle
    os.utime(artifacts._artifact_path(handle), (aged, aged))
    settings = ExecutionSettings()
    try:
        settings.update_retention({"harness_retention_days": 40})
        harness_retention.maintain(AgentDataStore(), set())
        assert artifacts._artifact_path(handle).exists()
        settings.update_retention({"harness_retention_days": 30})
        harness_retention.maintain(AgentDataStore(), set())
        assert not artifacts._artifact_path(handle).exists()
    finally:
        settings.update_retention({"harness_retention_days": RETENTION_DAYS["harness_retention_days"][2]})


def test_files_added_to_history_or_renewed_between_checks_survive(tmp_path, monkeypatch):
    """初筛后新提交的引用、新授权和读取都能保住候选文件。"""
    data = AgentDataStore()
    store, now, handles = _old_artifacts(tmp_path, "history", "granted", "read", "orphan")
    marker = store._scope_dir("session") / handles["orphan"]
    initial = {h: store._artifact_path(h).stat().st_size for h in handles.values()}
    kwargs = dict(retention=KEEP, now=now)
    # Commit from an independent session after the negative lookup. A real
    # grant and recall through a different store must also renew the file.
    original = harness_retention.lookup_references

    def discover(connection, candidates, **options):
        references = original(connection, candidates, **options)
        with reference_index.reference_session(data.database) as writer:
            writer.execute("SET lock_timeout='100ms'")
            writer.execute("INSERT INTO agent_artifacts(operation_id,kind,agent_id,created_at,extra) "
                           "VALUES ('racing','artifact','test',now(),%s)", (Jsonb(handles["history"]),))
        return references

    scope_markers = HarnessArtifactStore.scope_markers

    def grant_after_scan(self, candidates):
        markers = scope_markers(self, candidates)
        store.grant(scope="new", handles={handles["granted"]})
        store.read(handles["read"], scope="session")
        return markers

    monkeypatch.setattr(HarnessArtifactStore, "scope_markers", grant_after_scan)

    monkeypatch.setattr(harness_retention, "lookup_references", discover)
    result = harness_retention.collect_artifacts(data, tmp_path, **kwargs)
    assert (result.candidates, result.referenced_at_recheck, result.renewed_or_gone) == (4, 1, 2)
    assert (result.removed, result.removed_bytes) == (1, initial[handles["orphan"]])
    assert not marker.exists() and not store._artifact_path(handles["orphan"]).exists()
    assert store.read(handles["granted"], scope="new")["content"] == "granted"
    assert all(store._artifact_path(handles[name]).exists() for name in ("history", "granted", "read"))


def test_referenced_batch_needs_no_writer_fence(tmp_path):
    """整批已有引用时，可以在写事务尚未结束时完成检查。"""
    data = AgentDataStore()
    store, now, handles = _old_artifacts(tmp_path, "referenced")
    data.put_segment(segment_type="tool", content=handles["referenced"])
    remembered = set()
    with reference_index.reference_session(data.database) as writer, writer.transaction():
        writer.execute("INSERT INTO payloads(payload_ref,byte_length,content_type,body,created_at) "
                       "VALUES ('concurrent',0,'raw','','now')")
        result = collect_artifacts(data, tmp_path, retention=KEEP, now=now, known_references=remembered)
    assert (result.examined, result.referenced, result.candidates, result.stopped) == (1, 1, 0, "complete")
    # A later maintenance pass needs no database session for the same files.
    assert collect_artifacts(object(), tmp_path, retention=KEEP, now=now, known_references=remembered).examined == 0
    assert collect_artifacts(data, tmp_path, retention=KEEP, now=now, known_references=set()).referenced == 1
    assert store.read(handles["referenced"])["content"] == "referenced"


def test_reference_lookups_share_the_pass_budget_and_resume(tmp_path, monkeypatch):
    """已引用的历史也占用扫描预算。下一轮跳过已确认引用，仍复核并清理孤立文件。"""
    data = AgentDataStore()
    store, now, handles = _old_artifacts(tmp_path, "first", "second", "orphan")
    data.put_segment(segment_type="tool", content=[handles["first"], handles["second"]])
    expired = dict(store.expired_files(before=now - KEEP))
    monkeypatch.setattr(HarnessArtifactStore, "expired_files",
                        lambda self, *, before: ((h, expired[h]) for h in handles.values()))
    options = dict(retention=KEEP, now=now, limit=2, known_references=set())
    first = collect_artifacts(data, tmp_path, **options)
    assert (first.examined, first.referenced, first.stopped) == (2, 2, "limit")
    assert store._artifact_path(handles["orphan"]).exists()
    second = collect_artifacts(data, tmp_path, **options)
    assert (second.examined, second.removed, second.stopped) == (1, 1, "complete")
    assert not store._artifact_path(handles["orphan"]).exists()
    assert all(store._artifact_path(handles[name]).exists() for name in ("first", "second"))


def test_timed_out_final_reference_check_defers_unlink(tmp_path, monkeypatch):
    """复核语句超时后，文件及其会话授权仍可使用。"""
    data = AgentDataStore()
    store, now, handles = _old_artifacts(tmp_path, "orphan")
    discover = harness_retention.lookup_references

    def delay_recheck(connection, candidates, **options):
        result = discover(connection, candidates, **options)
        monkeypatch.setattr(reference_index, "BATCH_REFERENCE_QUERY",
                            "SELECT false AS present FROM pg_sleep(1) WHERE %s::text[] IS NOT NULL")
        return result

    monkeypatch.setattr(harness_retention, "lookup_references", delay_recheck)
    result = harness_retention.collect_artifacts(data, tmp_path, retention=KEEP, now=now)
    assert (result.candidates, result.removed, result.stopped) == (1, 0, "lookup_cancelled")
    assert store.read(handles["orphan"], scope="session")["content"] == "orphan"


def test_put_during_unlink_recreates_the_file_and_its_own_grant(tmp_path, monkeypatch):
    """独立写入者在删除期间重用同一 handle，等待旧授权清理后重建文件。"""
    from contextlib import contextmanager
    from threading import Event, local

    from management_portal.execution.harness import artifacts as storage

    data = AgentDataStore()
    store, now, handles = _old_artifacts(tmp_path, "reuse")
    handle = handles["reuse"]
    store.grant(scope="old-grant", handles={handle})
    path = store._artifact_path(handle)
    os.utime(path, (now - KEEP - 10,) * 2)

    unlink_started, writer_at_lock, writer_acquired = Event(), Event(), Event()
    actor = local()
    lock_stream = storage.lock_stream
    unlink = Path.unlink

    @contextmanager
    def observe_lock(stream):
        writer = getattr(actor, "writer", False)
        if writer:
            writer_at_lock.set()
        with lock_stream(stream):
            if writer:
                writer_acquired.set()
            yield

    def hold_unlink(target, *args, **kwargs):
        if target == path:
            unlink_started.set()
            assert writer_at_lock.wait(5)
            assert not writer_acquired.wait(0.05)
        return unlink(target, *args, **kwargs)

    def put_again():
        actor.writer = True
        return HarnessArtifactStore(tmp_path).put(scope="session", value="reuse")

    monkeypatch.setattr(storage, "lock_stream", observe_lock)
    monkeypatch.setattr(Path, "unlink", hold_unlink)
    with ThreadPoolExecutor(2) as jobs:
        cleanup = jobs.submit(collect_artifacts, data, tmp_path, retention=KEEP, now=now)
        assert unlink_started.wait(5)
        writer = jobs.submit(put_again)
        assert cleanup.result(timeout=5).removed == 1
        assert writer.result(timeout=5).handle == handle
    assert store.read(handle, scope="session")["content"] == "reuse"
    with pytest.raises(KeyError, match="not granted"):
        store.read(handle, scope="old-grant")
