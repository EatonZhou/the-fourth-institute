import psycopg
import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import time
import secrets

from management_common.portal.database import portal_database
from management_common.runtime_configuration import configuration
from management_portal.execution.harness.auto_policy import HarnessAutoPolicyStateStore
from management_portal.execution.harness.effectiveness import HarnessEffectivenessStore
from management_portal.execution.harness.evolution import HarnessEvolutionStore
from management_portal.execution.harness.evolution_evaluation import load_outcomes
from management_portal.execution.harness.storage_rollout import apply, rollback, status
from tests.support.harness_effectiveness_test_support import _decision
from tests.support.runtime_configuration_support import configured_runtime


def _install_and_apply():
    HarnessEvolutionStore().install()
    with portal_database(schema="harness_evolution").install_schema() as connection:
        HarnessEffectivenessStore.install_tables(connection)
    HarnessAutoPolicyStateStore().install()
    return apply()


def test_rolling_mirror_copies_auto_policy_both_ways_and_serializes_concurrent_writers(
    tmp_path, isolated_portal_case,
):
    with isolated_portal_case():
        receipt = _install_and_apply()
        old = portal_database(schema="harness_auto_policy")
        current = HarnessAutoPolicyStateStore()
        legacy_schema = old.schema
        current_schema = current.database.schema

        with old.connect() as connection:
            connection.execute(
                "INSERT INTO harness_auto_policy_state(scope,state_json,updated_at) "
                "VALUES (%s,%s,now()) ON CONFLICT(scope) DO UPDATE SET "
                "state_json=excluded.state_json,updated_at=excluded.updated_at",
                ("legacy", '{"generation":1}'),
            )
            connection.commit()
        assert current.load("legacy") == {"generation": 1}

        assert current.save("current", {"generation": 2})
        verified = current.flush_and_verify(["current"])
        assert verified["ok"] is True
        with old.connect() as connection:
            assert connection.execute(
                "SELECT state_json FROM harness_auto_policy_state WHERE scope='current'"
            ).fetchone()[0] == {"generation": 2}

        start = Barrier(2)

        def write(database, value):
            start.wait()
            with database.connect() as connection:
                connection.execute(
                    f'INSERT INTO "{database.schema}".harness_auto_policy_state '
                    "(scope,state_json,updated_at) VALUES ('race',%s,now()) "
                    "ON CONFLICT(scope) DO UPDATE SET state_json=excluded.state_json,updated_at=excluded.updated_at",
                    (value,),
                )
                connection.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(write, old, '{"writer":"legacy"}')
            b = pool.submit(write, current.database, '{"writer":"current"}')
            a.result(timeout=10)
            b.result(timeout=10)
        with old.connect() as connection:
            old_value = connection.execute(
                "SELECT state_json FROM harness_auto_policy_state WHERE scope='race'"
            ).fetchone()[0]
        with current.database.connect() as connection:
            new_value = connection.execute(
                "SELECT state_json FROM harness_auto_policy_state WHERE scope='race'"
            ).fetchone()[0]
        assert old_value == new_value
        assert receipt["packages"][0]["tables"]["harness_auto_policy_state"]["mirror"]
        assert legacy_schema != current_schema
        current.flush_and_verify(["current", "race"])


def test_auto_policy_retains_cache_snapshot_after_transient_write_failure(
    tmp_path, isolated_portal_case,
):
    with isolated_portal_case():
        _install_and_apply()
        store = HarnessAutoPolicyStateStore()
        original = store._write_batch
        failed_once = False

        def fail_once(batch, *, cleanup):
            nonlocal failed_once
            if not failed_once:
                failed_once = True
                return False
            return original(batch, cleanup=cleanup)

        store._write_batch = fail_once
        assert store.save("cache-retained", {"generation": 7})
        receipt = store.flush_and_verify(["cache-retained"], timeout=5)
        assert failed_once
        assert receipt["ok"] is True
        assert receipt["write_failure_count"] == 1
        assert store.load("cache-retained") == {"generation": 7}


def test_reapply_prefers_newer_canonical_policy_when_legacy_mirror_is_stale(
    tmp_path, isolated_portal_case,
):
    with isolated_portal_case():
        _install_and_apply()
        old = portal_database(schema="harness_auto_policy")
        current = HarnessAutoPolicyStateStore().database
        old_at = "2026-11-30 10:00:00+00"
        new_at = "2026-11-30 10:00:00.900+00"
        with current.connect() as connection:
            connection.execute(
                "DROP TRIGGER f5_sync_harness_auto_policy_state_row ON harness_auto_policy_state"
            )
            connection.execute(
                "DROP TRIGGER f5_lock_harness_auto_policy_state_statement ON harness_auto_policy_state"
            )
            connection.execute(
                "INSERT INTO harness_auto_policy_state(scope,state_json,updated_at) "
                "VALUES ('recovery','{\"generation\":2}',%s)", (new_at,),
            )
            connection.commit()
        with old.connect() as connection:
            connection.execute(
                "DROP TRIGGER f5_sync_harness_auto_policy_state_row ON harness_auto_policy_state"
            )
            connection.execute(
                "DROP TRIGGER f5_lock_harness_auto_policy_state_statement ON harness_auto_policy_state"
            )
            connection.execute(
                "INSERT INTO harness_auto_policy_state(scope,state_json,updated_at) "
                "VALUES ('recovery','{\"generation\":1}',%s)", (old_at,),
            )
            connection.commit()
        apply("auto-policy")
        with old.connect() as connection:
            assert connection.execute(
                "SELECT state_json FROM harness_auto_policy_state WHERE scope='recovery'"
            ).fetchone()[0] == {"generation": 2}
        with current.connect() as connection:
            assert connection.execute(
                "SELECT state_json FROM harness_auto_policy_state WHERE scope='recovery'"
            ).fetchone()[0] == {"generation": 2}


def test_apply_preserves_an_immutable_raw_legacy_snapshot(tmp_path, isolated_portal_case):
    with isolated_portal_case():
        namespace = f"{configuration().database_namespace[:24]}_bak_{secrets.token_hex(3)}"
        with configured_runtime(database_namespace=namespace):
            legacy = portal_database(schema="harness_auto_policy")
            with legacy.install_schema() as connection:
                HarnessAutoPolicyStateStore.install_tables(connection)
                connection.execute(
                    "INSERT INTO harness_auto_policy_state(scope,state_json,updated_at) "
                    "VALUES ('backup-scope','{\"profile\":\"original\"}','2026-11-30 09:00:00+00')"
                )
            HarnessEvolutionStore().install()
            applied = apply("auto-policy")
            backup = portal_database(schema="harness_evolution_backup")
            with backup.connect() as connection:
                snapshot = connection.execute(
                    "SELECT state_json FROM legacy_harness_auto_policy_state "
                    "WHERE scope='backup-scope'"
                ).fetchone()[0]
            assert snapshot == {"profile": "original"}
            assert applied["packages"][0]["package"] == "auto-policy"


def test_effectiveness_queue_barrier_readback_old_new_rows_and_rollback(
    tmp_path, isolated_portal_case,
):
    with isolated_portal_case():
        _install_and_apply()
        store = HarnessEffectivenessStore()
        try:
            store.record_turn(
                decision=_decision("rollout-turn"),
                details={"status": "completed", "total_wall_ms": 12},
                result={"output": "recorded"},
            )
            store.record_quality(
                "rollout-turn", passed=True, source="rollout-test",
                workload_family="single_media_large",
            )
            verified = store.flush_and_verify(
                observation_ids=("rollout-turn",), quality_ids=("rollout-turn",),
            )
            assert verified["ok"] is True
            assert verified["persisted_observation_ids"] == ["rollout-turn"]
            assert verified["persisted_quality_ids"] == ["rollout-turn"]

            legacy = portal_database(schema="harness_effectiveness")
            with legacy.connect() as connection:
                connection.execute(
                    "UPDATE harness_strategy_observations SET status='legacy-update' "
                    "WHERE execution_id='rollout-turn'"
                )
                connection.execute(
                    "UPDATE harness_quality_labels SET quality_reason='legacy-label' "
                    "WHERE execution_id='rollout-turn'"
                )
                connection.commit()
            with store.database.connect() as connection:
                row = connection.execute(
                    "SELECT o.status,q.quality_reason FROM harness_strategy_observations o "
                    "JOIN harness_quality_labels q USING(execution_id) "
                    "WHERE o.execution_id='rollout-turn'"
                ).fetchone()
                assert row == ("legacy-update", "legacy-label")
                assert connection.execute(
                    "SELECT quality_result FROM harness_observations WHERE execution_id='rollout-turn'"
                ).fetchone()[0] == "pass"

            current = store.database
            gate = Barrier(2)

            def update(database, status_value):
                gate.wait()
                with database.connect() as connection:
                    connection.execute(
                        "UPDATE harness_strategy_observations SET status=%s WHERE execution_id='rollout-turn'",
                        (status_value,),
                    )
                    connection.commit()

            with ThreadPoolExecutor(max_workers=2) as pool:
                old_write = pool.submit(update, legacy, "old-racer")
                new_write = pool.submit(update, current, "new-racer")
                old_write.result(timeout=10)
                new_write.result(timeout=10)
            with legacy.connect() as connection:
                old_value = connection.execute(
                    "SELECT status FROM harness_strategy_observations WHERE execution_id='rollout-turn'"
                ).fetchone()[0]
            with current.connect() as connection:
                new_value = connection.execute(
                    "SELECT status FROM harness_strategy_observations WHERE execution_id='rollout-turn'"
                ).fetchone()[0]
            assert old_value == new_value
            assert status()["mode"] == "status"
            rollback_receipt = rollback()
            assert rollback_receipt["packages"][1]["tables"]["harness_quality_labels"]["mirror"] is False
            with legacy.connect() as connection:
                assert connection.execute(
                    "SELECT quality_reason FROM harness_quality_labels WHERE execution_id='rollout-turn'"
                ).fetchone()[0] == "legacy-label"
        finally:
            apply()  # Return the shared fixture to its writable layout before teardown.
            store.close()


def test_effectiveness_verification_reports_failed_execution_ids(
    tmp_path, isolated_portal_case,
):
    with isolated_portal_case():
        _install_and_apply()
        store = HarnessEffectivenessStore()
        original = store._write
        store._write = lambda _kind, _payload: (_ for _ in ()).throw(RuntimeError("forced isolated write error"))
        try:
            store.record_quality("failed-write-id", passed=True, source="rollout-test")
            receipt = store.flush_and_verify(quality_ids=("failed-write-id",))
            assert receipt["ok"] is False
            assert receipt["write_failure_count"] == 1
            assert receipt["failed_execution_ids"] == ["failed-write-id"]
            assert receipt["missing_quality_ids"] == ["failed-write-id"]
        finally:
            store._write = original
            store.close()


def test_online_evaluation_reads_owner_view_from_canonical_schema(tmp_path, isolated_portal_case):
    with isolated_portal_case():
        _install_and_apply()
        store = HarnessEffectivenessStore()
        try:
            store.record_turn(
                decision=_decision("online-owner-view"),
                details={"status": "completed", "total_wall_ms": 9},
                result={"output": "persisted"},
            )
            receipt = store.flush_and_verify(observation_ids=("online-owner-view",))
            assert receipt["ok"] is True
            rows = load_outcomes(since=time.time() - 60, provider="codex")
            assert [row.execution_id for row in rows] == ["online-owner-view"]
        finally:
            store.close()


def test_old_cleanup_after_layout_rollback_stays_deleted_on_reactivation(isolated_portal_case):
    with isolated_portal_case():
        _install_and_apply()
        old = portal_database(schema="harness_auto_policy")
        canonical = portal_database(schema="harness_evolution")
        with old.connect() as connection:
            connection.execute(
                "INSERT INTO harness_auto_policy_state(scope,state_json,updated_at) "
                "VALUES (%s,%s,now())", ("retired", "{}")
            )
        rollback("auto-policy")
        with old.connect() as connection:
            assert connection.execute(
                "DELETE FROM harness_auto_policy_state WHERE scope=%s", ("retired",)
            ).rowcount == 1
        apply("auto-policy")
        for database in (old, canonical):
            with database.connect() as connection:
                assert connection.execute(
                    "SELECT count(*) FROM harness_auto_policy_state WHERE scope=%s", ("retired",)
                ).fetchone()[0] == 0

@pytest.mark.parametrize("package,legacy_schema,table,key,value,insert", [
    ("auto-policy", "harness_auto_policy", "harness_auto_policy_state", "scope", "state_json",
     "INSERT INTO harness_auto_policy_state(scope,state_json,updated_at) VALUES (%s,'{}',now())"),
    ("effectiveness", "harness_effectiveness", "harness_quality_labels", "execution_id", "quality_reason",
     "INSERT INTO harness_quality_labels(execution_id,quality_result,quality_source,load_family,updated_at) "
     "VALUES (%s,'pass','test','simple',now())"),
])
def test_rollback_preserves_legacy_authority_until_explicit_apply(
    isolated_portal_case, package, legacy_schema, table, key, value, insert,
):
    from management_portal.execution.schema import install_execution_schema

    with isolated_portal_case():
        _install_and_apply()
        old = portal_database(schema=legacy_schema)
        current = portal_database(schema="harness_evolution")
        with old.connect() as connection:
            for identity in ("removed", "updated"):
                connection.execute(insert, (identity,))
        rollback(package)
        with old.connect() as connection:
            connection.execute(f"DELETE FROM {table} WHERE {key}='removed'")
            connection.execute(f"UPDATE {table} SET {value}=%s, updated_at='2001-01-01' "
                               f"WHERE {key}='updated'", ('"edited"',))
            connection.execute(insert, ("late",))
        with pytest.raises(psycopg.errors.RaiseException, match="rolled back"):
            with current.connect() as connection:
                connection.execute(insert, ("orphan",))
        assert rollback(package)["packages"][0]["already_rolled_back"]
        with pytest.raises(RuntimeError, match="explicit apply required"):
            install_execution_schema()
        assert status(package)["packages"][0]["tables"][table]["legacy_authoritative"]
        with old.connect() as connection:
            expected = connection.execute(f"SELECT * FROM {table} ORDER BY {key}").fetchall()
        apply(package)
        assert apply(package)["packages"][0]["already_installed"]
        with current.connect() as connection:
            actual = connection.execute(f"SELECT * FROM {table} ORDER BY {key}").fetchall()
            assert actual == expected
            with portal_database(schema="harness_evolution_backup").connect() as backup:
                assert backup.execute(f"SELECT count(*) FROM legacy_{table} WHERE {key}='late'").fetchone()[0] == 0


def test_rolling_measurement_flags_retain_the_integer_legacy_representation(isolated_portal_case):
    with isolated_portal_case():
        namespace = f"{configuration().database_namespace[:24]}_flag_{secrets.token_hex(3)}"
        with configured_runtime(database_namespace=namespace):
            from management_portal.execution.schema import ExecutionSettings
            with portal_database(schema="execution_runtime").install_schema() as connection:
                ExecutionSettings.install_tables(connection)
            old = portal_database(schema="harness_effectiveness")
            with old.install_schema() as connection:
                HarnessEffectivenessStore.install_tables(connection)
                connection.execute("DROP VIEW harness_observations")
                for field in ("provider_latency_observed", "queue_wait_observed"):
                    connection.execute(f"ALTER TABLE harness_strategy_observations ALTER COLUMN {field} DROP DEFAULT")
                    connection.execute(f"ALTER TABLE harness_strategy_observations ALTER COLUMN {field} "
                                       f"TYPE bigint USING {field}::integer::bigint")
                    connection.execute(f"ALTER TABLE harness_strategy_observations ALTER COLUMN {field} SET DEFAULT 0")
            apply("effectiveness")
            store = HarnessEffectivenessStore()
            try:
                store.record_turn(decision=_decision("flag-row"), details={"status": "completed", "total_wall_ms": 12},
                                  result={"output": "persisted"})
                assert store.flush_and_verify(observation_ids=("flag-row",))["ok"]
                with old.connect() as connection:
                    connection.execute("UPDATE harness_strategy_observations SET provider_latency_observed=1, "
                                       "queue_wait_observed=0 WHERE execution_id='flag-row'")
                with store.database.connect() as connection:
                    assert connection.execute("SELECT provider_latency_observed,queue_wait_observed FROM "
                                              "harness_strategy_observations WHERE execution_id='flag-row'").fetchone() == (True,False)
                    connection.execute("UPDATE harness_strategy_observations SET queue_wait_observed=true "
                                       "WHERE execution_id='flag-row'")
                with old.connect() as connection:
                    assert connection.execute("SELECT queue_wait_observed,pg_typeof(queue_wait_observed)::text "
                                              "FROM harness_strategy_observations WHERE execution_id='flag-row'").fetchone() == (1,"bigint")
                rollback("effectiveness")
                apply("effectiveness")
            finally:
                store.close()
