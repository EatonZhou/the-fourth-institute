""":design: decision_71aa039e3211"""
from copy import deepcopy

import pytest

from management_portal.society_service import lineage_primitives
from management_portal.society_service import lineage_program_runtime as runtime
from management_portal.society_service import program_work_storage as work
from management_portal.society_service.coordinator import LineageCoordinator
from management_portal.society_service.state_store import get_lineage_data_store


LINEAGE = "lineage_aabbccddeeff"
# RUNTIME_NORMALIZATION → digest of the rule's source (_rule_source).






@pytest.fixture
def database(monkeypatch):
    store = get_lineage_data_store()
    store.put_lineage_definition(LINEAGE, {
        "lineage_id": LINEAGE, "title": "Runtime normalization",
        "nodes": [], "edges": [], "program": {},
    }, {"lineage_id": LINEAGE})
    monkeypatch.setattr(runtime, "_trust", (float("-inf"), False))
    return store.database


def test_reads_trust_stored_runtime_once_this_rule_migrated_it(database, monkeypatch):
    """运行时读取在本规则迁移过已存数据后直接返回已存对象

    Until migrate_stored_runtime has renormalized every stored object, reads
    normalize. After it, they return the stored objects as they are, and a
    second migration has nothing to do.
    """
    def recheck():
        monkeypatch.setattr(runtime, "_trust", (float("-inf"), False))

    # Written under an older rule: this one drops the repeated cursor.
    with work.transaction(database, LINEAGE) as state:
        state["event_sources"] = {"source": {"consumed_cursors": ["one", "one", "two"]}}
    database.write(lambda connection: connection.execute(
        "INSERT INTO lineage_meta(key, value) VALUES (%s, %s)",
        (runtime._NORMALIZATION_KEY, str(runtime.RUNTIME_NORMALIZATION - 1)),
    ))
    normalized = {"consumed_cursors": ["one", "two"]}
    assert runtime.read_runtime(LINEAGE)["event_sources"]["source"] == normalized
    assert runtime.migrate_stored_runtime() == {
        "normalization": runtime.RUNTIME_NORMALIZATION, "lineages": 1, "migrated": 1,
    }
    with database.read() as connection:
        assert work.read(connection, LINEAGE)["event_sources"]["source"] == normalized
        assert runtime._stored_normalization(connection) == runtime.RUNTIME_NORMALIZATION
    recheck()
    def refuse(*_args):
        pytest.fail("a trusted read normalized")
    monkeypatch.setattr(runtime, "_normalize", refuse)
    monkeypatch.setattr(runtime, "_normalize_object", refuse)
    assert runtime.read_runtime(LINEAGE) == {**runtime.empty_runtime(), "event_sources": {"source": normalized}}
    assert runtime._read_object(LINEAGE, "event_sources", "source") == normalized
    assert runtime.migrate_stored_runtime() == {
        "normalization": runtime.RUNTIME_NORMALIZATION, "lineages": 0, "migrated": 0,
    }


def test_migration_locks_runtime_objects_in_lock_order(database, caplog):
    """迁移已存运行时数据时按锁顺序加锁

    Every runtime writer locks a Lineage's objects in LOCK_ORDER, which puts
    the expiry notices between the wires and the operators. A migration that
    locks the notices after the operators can deadlock with such a writer.
    """
    with work.transaction(database, LINEAGE) as state:
        state["event_sources"] = {"source": {"consumed_cursors": ["one", "one"]}}
        state["expired_deliveries"] = [{"event_source_id": "source", "wire_id": "wire", "cursor": "expired_cursor",
                                        "event": {}, "expired_at": "2026-10-29T00:00:00Z"}]
        state["operators"] = {"operator": {"cursor": "checkpoint"}}
    database.write(lambda connection: connection.execute(
        "INSERT INTO lineage_meta(key, value) VALUES (%s, %s)",
        (runtime._NORMALIZATION_KEY, str(runtime.RUNTIME_NORMALIZATION - 1)),
    ))
    caplog.clear()
    with caplog.at_level("WARNING", logger=work.__name__):
        assert runtime.migrate_stored_runtime()["lineages"] == 1
    assert not [record for record in caplog.records if "out of order" in record.getMessage()]


def test_reads_normalize_when_another_rule_wrote_the_stored_runtime(database, monkeypatch):
    """已存数据由别的规则版本写入时读取仍做规范化

    A Dev SocietyService running an unpublished rule finds the published
    number in lineage_meta, so it keeps normalizing what it reads.
    """
    held = {"claim_token": "claim_original", "cursor": "held_cursor",
            "owner_recovery_checked": True,
            "recovery_blocked": {"reason": "manual_recovery"}, "opaque_history": {"keep": True}}
    expired = {"wire_id": "wire", "cursor": "expired_cursor",
               "recovery_blocked": {"reason": "manual_recovery"}, "opaque_history": ["keep"]}
    raw = {"event_sources": {"source": {"consumed_cursors": ["one", "one"]}},
           "event_wires": {"wire": {"pending_events": [held]}},
           "operators": {"operator": {"cursor": "original_checkpoint", "message_id": "msg_original"}},
           "delivery_profiles": {"msg_original": {"isolated": True}},
           "expired_deliveries": [expired]}
    with work.transaction(database, LINEAGE) as state:
        for field, value in raw.items():
            state[field] = deepcopy(value)
    database.write(lambda connection: connection.execute(
        "INSERT INTO lineage_meta(key, value) VALUES (%s, %s)",
        (runtime._NORMALIZATION_KEY, str(runtime.RUNTIME_NORMALIZATION - 1)),
    ))
    assert runtime.read_runtime(LINEAGE)["event_sources"]["source"] == {"consumed_cursors": ["one"]}
    assert runtime._read_object(LINEAGE, "event_sources", "source") == {"consumed_cursors": ["one"]}

    def row_keys(connection):
        return {table: list(connection.execute(
            "SELECT " + ",".join(columns[:-1]) + " FROM " + table + " ORDER BY 1,2"
        ).fetchall()) for table, columns in work.COLUMNS.items()}

    with database.read() as connection:
        assert work.read(connection, LINEAGE) == raw  # Reads never rewrite old records.
        before_keys = row_keys(connection)
    normalize = runtime._normalize_object
    def fail_after_source(field, key, value):
        if field == "operators":
            raise RuntimeError("injected migration failure")
        return normalize(field, key, value)
    with monkeypatch.context() as patched:
        patched.setattr(runtime, "_normalize_object", fail_after_source)
        with pytest.raises(RuntimeError, match="injected migration failure"):
            runtime.migrate_stored_runtime()
    with database.read() as connection:
        assert runtime._stored_normalization(connection) == runtime.RUNTIME_NORMALIZATION - 1
        assert work.read(connection, LINEAGE) == raw
        assert row_keys(connection) == before_keys

    assert runtime.migrate_stored_runtime()["normalization"] == runtime.RUNTIME_NORMALIZATION
    with database.read() as connection:
        assert runtime._stored_normalization(connection) == runtime.RUNTIME_NORMALIZATION
        assert work.read(connection, LINEAGE) == {
            **raw, "event_sources": {"source": {"consumed_cursors": ["one"]}},
        }
        assert row_keys(connection) == before_keys


def test_the_coordinator_records_the_runtime_migration_it_ran_at_start():
    """协调器启动时迁移一次已存运行时并记录结果"""
    calls = []
    coordinator = LineageCoordinator(
        resume_residents=lambda: {}, resume_resident=lambda _: {}, reconcile_all=lambda: {},
        reconcile_lineage=lambda _: {},
        migrate_runtime=lambda: calls.append(1) or {"normalization": 1, "lineages": 3, "migrated": 2},
    )
    coordinator._migrate_stored_runtime()
    assert calls == [1]
    assert coordinator.snapshot()["last_runtime_migration"]["migrated"] == 2
