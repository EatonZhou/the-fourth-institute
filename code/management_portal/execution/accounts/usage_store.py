"""Durable native account daily totals, independent of presentation caches."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date

from management_common.portal.database import portal_database
from management_common.database.time import instant, epoch_seconds


class AccountUsageStore:
    def __init__(self):
        # The legacy relations remain the physical partition leaves after cutover.
        # Old binaries continue to use them; compatible binaries route through the
        # partitioned owner once its transactional activation row is visible.
        self.database = portal_database(schema="execution_account_usage")
        self.owner_database = portal_database(schema="execution_accounts")

    def install(self):
        with self.database.install_schema() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS accounts (
                provider TEXT NOT NULL, account_id TEXT NOT NULL,
                observed_at TIMESTAMPTZ NOT NULL,
                PRIMARY KEY (provider, account_id))""")
            connection.execute("""CREATE TABLE IF NOT EXISTS daily_usage (
                provider TEXT NOT NULL, account_id TEXT NOT NULL,
                day DATE NOT NULL, tokens BIGINT NOT NULL CHECK (tokens >= 0),
                observed_at TIMESTAMPTZ NOT NULL,
                PRIMARY KEY (provider, account_id, day))""")

    @contextmanager
    def _connection(self):
        with self.database.transaction() as connection:
            owner_schema = self.owner_database.schema
            marker = f'{owner_schema}.account_usage_partition_state'
            exists = connection.execute("SELECT to_regclass(%s)", (marker,)).fetchone()[0]
            active = False
            if exists is not None:
                row = connection.execute(
                    f'SELECT status FROM "{owner_schema}".account_usage_partition_state '
                    "WHERE singleton=1 FOR SHARE"
                ).fetchone()
                active = row is not None and row["status"] == "active"
            if active:
                # Keep route selection and all following reads/writes in the same
                # transaction. The marker row lock fences rollback/cutover.
                connection.execute(f'SET LOCAL search_path TO "{owner_schema}"')
            yield connection, active

    @staticmethod
    def _read(connection, provider, account_id, *, partitioned=False):
        service_filter = " AND service='execution'" if partitioned else ""
        account = connection.execute(
            "SELECT observed_at FROM accounts WHERE provider=%s AND account_id=%s" + service_filter,
            (provider, account_id),
        ).fetchone()
        if account is None:
            return {}
        rows = connection.execute(
            "SELECT day, tokens FROM daily_usage WHERE provider=%s AND account_id=%s" + service_filter + " ORDER BY day",
            (provider, account_id),
        ).fetchall()
        return {"status": "stale", "observed_at": epoch_seconds(account["observed_at"]),
                "daily_buckets": [{"date": str(row["day"]), "tokens": row["tokens"]} for row in rows]}

    def read(self, provider, account_id):
        with self._connection() as connection:
            return self._read(connection[0], provider, account_id, partitioned=connection[1])

    def save(self, provider, account_id, sample, *, observed_at):
        observed_at = instant(observed_at)
        buckets = sample.get("daily_buckets")
        if sample.get("status") != "ok" or not isinstance(buckets, list):
            raise ValueError("Account usage is incomplete")
        daily = {}
        for bucket in buckets:
            day = date.fromisoformat(bucket["date"]).isoformat()
            tokens = bucket.get("tokens")
            if type(tokens) is not int or tokens < 0 or day in daily:
                raise ValueError("Invalid account usage bucket")
            daily[day] = tokens
        with self._connection() as connection:
            db, partitioned = connection
            if partitioned:
                db.execute(
                    "INSERT INTO accounts(service,provider,account_id,observed_at) VALUES('execution',%s,%s,%s) "
                    "ON CONFLICT(service,provider,account_id) DO UPDATE SET observed_at="
                    "GREATEST(accounts.observed_at,EXCLUDED.observed_at)",
                    (provider, account_id, observed_at),
                )
            else:
                db.execute(
                    "INSERT INTO accounts(provider,account_id,observed_at) VALUES(%s,%s,%s) "
                    "ON CONFLICT(provider,account_id) DO UPDATE SET observed_at="
                    "GREATEST(accounts.observed_at,EXCLUDED.observed_at)",
                    (provider, account_id, observed_at),
                )
            daily_table = "daily_usage"
            service_filter = " AND service='execution'" if partitioned else ""
            if not daily and db.execute(
                "SELECT 1 FROM daily_usage WHERE provider=%s AND account_id=%s" + service_filter + " LIMIT 1",
                (provider, account_id),
            ).fetchone():
                raise ValueError("Account usage unexpectedly omitted all historical days")
            # Missing days are not zero. Only explicitly returned dates are updated;
            # an older response from another service cannot overwrite a newer one.
            if partitioned:
                db.executemany(
                    "INSERT INTO daily_usage(service,provider,account_id,day,tokens,observed_at) "
                    "VALUES('execution',%s,%s,%s,%s,%s) "
                    "ON CONFLICT(service,provider,account_id,day) DO UPDATE SET "
                    "tokens=EXCLUDED.tokens,observed_at=EXCLUDED.observed_at "
                    "WHERE daily_usage.observed_at <= EXCLUDED.observed_at",
                    [(provider, account_id, day, tokens, observed_at) for day, tokens in sorted(daily.items())],
                )
            else:
                db.executemany(
                    "INSERT INTO daily_usage(provider,account_id,day,tokens,observed_at) VALUES(%s,%s,%s,%s,%s) "
                    "ON CONFLICT(provider,account_id,day) DO UPDATE SET "
                    "tokens=EXCLUDED.tokens,observed_at=EXCLUDED.observed_at "
                    "WHERE daily_usage.observed_at <= EXCLUDED.observed_at",
                    [(provider, account_id, day, tokens, observed_at) for day, tokens in sorted(daily.items())],
                )
            return {**self._read(db, provider, account_id, partitioned=partitioned), "status": "ok"}
