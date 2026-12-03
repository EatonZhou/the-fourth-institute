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
from management_portal.execution.harness.effectiveness import HarnessEffectivenessStore
from management_portal.execution.harness.evolution import HarnessEvolutionStore
from management_portal.execution.harness.evolution_offline import TurnCalls, load_turn_calls
from management_portal.execution.harness.retention import prune_artifacts
from management_portal.execution.service_settings import RETENTION_DAYS, ExecutionSettings
from tests.support.database_test_support import connect
from tests.support.harness_effectiveness_test_support import _decision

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
    assert prune_artifacts(data, root, retention=KEEP, now=now) == 1
    for name, handle in handles.items():
        assert artifacts._artifact_path(handle).exists() is (name != "orphan")
        assert (artifacts._scope_dir("session") / handle).exists() is (name != "orphan")
    assert artifacts.read(handles["segment"])["handle"] == handles["segment"]


def test_retention_skips_database_when_no_artifact_has_expired(tmp_path):
    """没有过期 artifact 时清理不查询数据库"""
    root = tmp_path / "harness-artifacts"
    artifacts = HarnessArtifactStore(root)
    artifacts.put(scope="session", value="recent")
    assert prune_artifacts(object(), root, retention=KEEP) == 0


def test_artifact_reuse_renews_retention(tmp_path):
    """重复写入相同内容的 artifact 会刷新它的保留期"""
    store = HarnessArtifactStore(tmp_path)
    handle = store.put(scope="session", value="same output").handle
    old = time.time() - KEEP - 10
    os.utime(store._artifact_path(handle), (old, old))
    assert store.put(scope="session", value="same output").handle == handle
    assert prune_artifacts(object(), tmp_path, retention=KEEP) == 0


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
    assert prune_artifacts(data, tmp_path, retention=KEEP, now=now) == 0

    def build():
        with reference_index.reference_session(database) as builder:
            reference_index.build_indexes(builder)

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
        assert reference_index.index_states(observer) == {("payloads_harness_handles_v1_gin", "payloads"): False}
        assert prune_artifacts(data, tmp_path, retention=KEEP, now=now) == 0

        jobs.submit(build).result(timeout=8)
        observer.execute("DROP INDEX CONCURRENTLY payloads_harness_handles_v1_gin")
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
    assert prune_artifacts(data, tmp_path, retention=KEEP, now=now) == 1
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
            assert prune_artifacts(data, tmp_path, retention=KEEP, now=now) == 0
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

        discover = HarnessArtifactStore.expired_handles

        def renew_after_discovery(self, *, before):
            for handle in discover(self, before=before):
                if handle == handles["renewed"]:
                    store.put(scope="session", value="renewed")
                yield handle

        monkeypatch.setattr(Path, "unlink", inspect_unlink)
        monkeypatch.setattr(HarnessArtifactStore, "expired_handles", renew_after_discovery)
        assert prune_artifacts(data, tmp_path, retention=KEEP, now=now) == 1
        assert attempted == [store._artifact_path(handles["orphan"])]
    # Historical references may be embedded in prose, binary values, or longer tokens.
    assert {name for name, handle in handles.items() if store._artifact_path(handle).exists()} == (handles.keys() - {"orphan"})


def test_observations_are_pruned_in_bounded_batches():
    """过期的 Harness 策略观测按限定数量分批删除"""
    store = HarnessEffectivenessStore()
    try:
        for execution_id in ("old-a", "old-b", "current"):
            store.record_turn(decision=_decision(execution_id), details={"status": "completed"}, result=None)
        store.flush()
        with connect(store.database) as connection:
            connection.execute("UPDATE harness_strategy_observations SET recorded_at=to_timestamp(1) WHERE execution_id LIKE 'old-%%'")
        assert store.prune(before=time.time() - KEEP, limit=1) == 1
        assert store.prune(before=time.time() - KEEP, limit=1) == 1
        assert store.prune(before=time.time() - KEEP, limit=1) == 0
        with connect(store.database) as connection:
            assert connection.execute("SELECT execution_id FROM harness_strategy_observations").fetchone()[0] == "current"
    finally:
        store.close()


def test_retention_period_covers_every_harness_evaluation_window():
    """harness_retention_days 的下限覆盖所有 Harness 评估所需的时间窗口"""
    from management_portal.execution.harness.evolution_evaluation import EvolutionCriteria

    criteria = EvolutionCriteria()
    minimum, _maximum, default = RETENTION_DAYS["harness_retention_days"]
    assert minimum >= max(criteria.maximum_challenger_days, criteria.offline_days, criteria.traffic_days)
    assert default >= minimum


def test_cleanup_follows_the_administrator_retention_period(tmp_path, monkeypatch):
    """Harness 清理按管理员设置的保留天数删除观测、调用记录和无引用 artifact

    Evidence, recorded calls and unreferenced artifacts 35 days old outlive 40 days, not 30."""
    aged = time.time() - 35 * 86400
    observations = HarnessEffectivenessStore()
    monkeypatch.setattr(HarnessEffectivenessStore, "shared", classmethod(lambda cls: observations))
    monkeypatch.setattr(config, "execution_state_root", lambda: tmp_path)
    artifacts = HarnessArtifactStore(tmp_path / "harness-artifacts")
    handle = artifacts.put(scope="session", value="old output").handle
    os.utime(artifacts._artifact_path(handle), (aged, aged))
    calls = HarnessEvolutionStore()
    calls.write_turn_calls([TurnCalls(
        execution_id="aged-turn", agent_id="resident-test", provider="claude",
        cell="claude/repository_work", arm="champion", version=1, recorded_at=aged,
    )], keep_since=0)
    settings = ExecutionSettings()
    try:
        observations.record_turn(decision=_decision("aged-observation"), details={"status": "completed"}, result=None)
        observations.flush()
        with connect(observations.database) as connection:
            connection.execute("UPDATE harness_strategy_observations SET recorded_at=to_timestamp(%s)", (aged,))

        def kept():
            with connect(observations.database) as connection:
                observed = connection.execute("SELECT count(*) FROM harness_strategy_observations").fetchone()[0]
            return (observed, len(load_turn_calls(since=0, store=calls)), artifacts._artifact_path(handle).exists())

        settings.update_retention({"harness_retention_days": 40})
        harness_retention.maintain(AgentDataStore())
        assert kept() == (1, 1, True)
        settings.update_retention({"harness_retention_days": 30})
        harness_retention.maintain(AgentDataStore())
        assert kept() == (0, 0, False)
    finally:
        settings.update_retention({"harness_retention_days": RETENTION_DAYS["harness_retention_days"][2]})
        observations.close()
