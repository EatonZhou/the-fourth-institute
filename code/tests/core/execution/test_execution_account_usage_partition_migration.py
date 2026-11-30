"""Real PostgreSQL compatibility evidence for account usage partition cutover."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Thread
from datetime import datetime, timezone

import pytest

from management_common.portal.database import portal_database
from management_portal.execution.accounts.usage_store import AccountUsageStore
from management_portal.execution.accounts.usage_partition_migration import (
    activate_usage_partition_migration,
    prepare_usage_partition_migration,
    readback_usage_partition_migration,
    rollback_usage_partition_migration,
)


def _sample(day, tokens):
    return {"status": "ok", "daily_buckets": [{"date": day, "tokens": tokens}]}


def _legacy_writer(provider, account_id, observed_at, tokens):
    """The pre-cutover binary's actual unqualified INSERT/ON CONFLICT contract."""
    db = portal_database(schema="execution_account_usage")
    with db.transaction() as connection:
        connection.execute(
            "INSERT INTO accounts(provider,account_id,observed_at) VALUES(%s,%s,%s) "
            "ON CONFLICT(provider,account_id) DO UPDATE SET observed_at="
            "GREATEST(accounts.observed_at,EXCLUDED.observed_at)",
            (provider, account_id, datetime.fromtimestamp(observed_at, timezone.utc)),
        )
        connection.execute(
            "INSERT INTO daily_usage(provider,account_id,day,tokens,observed_at) VALUES(%s,%s,'2026-09-01',%s,%s) "
            "ON CONFLICT(provider,account_id,day) DO UPDATE SET tokens=EXCLUDED.tokens, "
            "observed_at=EXCLUDED.observed_at WHERE daily_usage.observed_at<=EXCLUDED.observed_at",
            (provider, account_id, tokens, datetime.fromtimestamp(observed_at, timezone.utc)),
        )


def test_usage_partition_migration_keeps_old_and_new_writers_on_same_rows_and_rolls_back():
    store = AccountUsageStore()
    store.install()
    store.save("codex", "one", _sample("2026-09-01", 10), observed_at=1000)
    before = prepare_usage_partition_migration()
    # The compatible package remains usable before activation; no data is copied.
    store.save("codex", "one", _sample("2026-09-02", 20), observed_at=2000)
    assert store.read("codex", "one")["daily_buckets"] == [
        {"date": "2026-09-01", "tokens": 10}, {"date": "2026-09-02", "tokens": 20},
    ]
    attached = activate_usage_partition_migration()
    assert attached["active"] and attached["indexes_valid"] and attached["digest_matches"]
    assert all(row["service_rows_valid"] and row["service_check_valid"] and row["legacy_primary_key_valid"]
               for row in attached["tables"].values())
    store.install()  # startup installation is idempotent after the child is attached
    for table in ("accounts", "daily_usage"):
        assert attached["tables"][table]["attached"]
        assert attached["tables"][table]["parent_oid"] != attached["tables"][table]["child_oid"]

    # A still-running old monitor writes directly to the old relation while the
    # new store writes through the partitioned parent. They address one row set.
    _legacy_writer("codex", "one", 3000, 30)
    newer = store.save("codex", "one", _sample("2026-09-01", 40), observed_at=4000)
    assert newer["daily_buckets"] == [
        {"date": "2026-09-01", "tokens": 40}, {"date": "2026-09-02", "tokens": 20},
    ]
    _legacy_writer("codex", "one", 2500, 25)
    assert store.read("codex", "one")["daily_buckets"][0]["tokens"] == 40
    assert readback_usage_partition_migration()["digest_matches"]
    legacy_schema = portal_database(schema="execution_account_usage").schema
    owner_schema = portal_database(schema="execution_accounts").schema
    owner_db = portal_database(schema="execution_accounts")
    with owner_db.read_transaction() as connection:
        for table, columns in (
            ("accounts", "provider,account_id,observed_at"),
            ("daily_usage", "provider,account_id,day,tokens,observed_at"),
        ):
            # Exact bidirectional row comparison supplements the bounded digest.
            difference = connection.execute(
                f"SELECT count(*) FROM ((SELECT {columns} FROM \"{legacy_schema}\".\"{table}\") "
                f"EXCEPT ALL (SELECT {columns} FROM \"{owner_schema}\".\"{table}\" WHERE service='execution')) d"
            ).fetchone()[0]
            reverse = connection.execute(
                f"SELECT count(*) FROM ((SELECT {columns} FROM \"{owner_schema}\".\"{table}\" WHERE service='execution') "
                f"EXCEPT ALL (SELECT {columns} FROM \"{legacy_schema}\".\"{table}\")) d"
            ).fetchone()[0]
            assert difference == reverse == 0
        connection.execute("SET LOCAL enable_seqscan=off")
        plan = " ".join(str(row["QUERY PLAN"]) for row in connection.execute(
            "EXPLAIN SELECT tokens FROM daily_usage WHERE service='execution' "
            "AND provider='codex' AND account_id='one' AND day='2026-09-01'"
        ))
        assert "daily_usage_execution_partition_key" in plan

    # New and old concurrent writers retain observed_at ordering and date union.
    gate = Event()
    def old():
        gate.wait()
        _legacy_writer("codex", "one", 5000, 50)
    def new():
        gate.wait()
        store.save("codex", "one", _sample("2026-09-01", 60), observed_at=6000)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(old), pool.submit(new)]
        gate.set()
        for future in futures:
            future.result(timeout=10)
    assert store.read("codex", "one")["daily_buckets"][0]["tokens"] == 60

    assert rollback_usage_partition_migration()["legacy_rows_preserved"]
    rolled = AccountUsageStore().read("codex", "one")
    assert rolled["daily_buckets"] == [
        {"date": "2026-09-01", "tokens": 60}, {"date": "2026-09-02", "tokens": 20},
    ]
    # Rows remain in the original physical child, with stable OID and no stale-copy restore.
    old_db = portal_database(schema="execution_account_usage")
    with old_db.read_transaction() as connection:
        assert connection.execute(
            "SELECT count(*) FROM daily_usage WHERE provider='codex' AND account_id='one'"
        ).fetchone()[0] == 2


def test_activation_lock_timeout_is_atomic_and_retryable():
    AccountUsageStore().install()
    prepare_usage_partition_migration()
    old_db = portal_database(schema="execution_accounts")
    locked, release = Event(), Event()

    def hold_child_lock():
        with old_db.transaction() as connection:
            connection.execute("LOCK TABLE accounts IN ACCESS EXCLUSIVE MODE")
            locked.set()
            release.wait(5)

    holder = Thread(target=hold_child_lock)
    holder.start()
    assert locked.wait(5)
    try:
        with pytest.raises(Exception):
            activate_usage_partition_migration(lock_timeout="100ms")
        assert not readback_usage_partition_migration().get("active", False)
    finally:
        release.set()
        holder.join(5)
    result = activate_usage_partition_migration(lock_timeout="2s")
    assert result["active"] and result["indexes_valid"] and result["digest_matches"]
    rollback_usage_partition_migration()


def test_prepare_and_activation_are_idempotent_and_keep_missing_dates():
    store = AccountUsageStore()
    store.install()
    store.save("codex", "one", _sample("2026-09-01", 1), observed_at=1)
    prepare_usage_partition_migration()
    prepare_usage_partition_migration()
    first = activate_usage_partition_migration()
    second = activate_usage_partition_migration()
    assert first["tables"] == second["tables"]
    store.save("codex", "one", _sample("2026-09-03", 3), observed_at=3)
    assert store.read("codex", "one")["daily_buckets"] == [
        {"date": "2026-09-01", "tokens": 1}, {"date": "2026-09-03", "tokens": 3},
    ]
    rollback_usage_partition_migration()
