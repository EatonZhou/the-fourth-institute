"""Durable native account daily totals, independent of presentation caches."""
from __future__ import annotations

from datetime import date

from management_common.portal.database import portal_database
from management_common.database.time import instant, epoch_seconds


class AccountUsageStore:
    def __init__(self):
        self.database = portal_database(schema="execution_account_usage")

    def install(self):
        with self.database.install_schema() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS daily_usage (
                provider TEXT NOT NULL, account_id TEXT NOT NULL,
                day DATE NOT NULL, tokens BIGINT NOT NULL CHECK (tokens >= 0),
                observed_at TIMESTAMPTZ NOT NULL,
                PRIMARY KEY (provider, account_id, day))""")

    @staticmethod
    def _read(connection, provider, account_id):
        rows = connection.execute(
            "SELECT day,tokens,observed_at FROM daily_usage WHERE provider=%s AND account_id=%s ORDER BY day",
            (provider,account_id),
        ).fetchall()
        if not rows:
            return {}
        return {"status": "stale", "observed_at": epoch_seconds(max(row["observed_at"] for row in rows)),
                "daily_buckets": [{"date": str(row["day"]), "tokens": row["tokens"]} for row in rows]}

    def read(self, provider, account_id):
        with self.database.read() as connection:
            return self._read(connection, provider, account_id)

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
        with self.database.transaction() as db:
            if not daily:
                if self._read(db, provider, account_id):
                    raise ValueError("Account usage unexpectedly omitted all historical days")
                return {"status":"ok", "observed_at":epoch_seconds(observed_at), "daily_buckets":[]}
            db.executemany(
                "INSERT INTO daily_usage(provider,account_id,day,tokens,observed_at) VALUES(%s,%s,%s,%s,%s) "
                "ON CONFLICT(provider,account_id,day) DO UPDATE SET "
                "tokens=EXCLUDED.tokens,observed_at=EXCLUDED.observed_at "
                "WHERE daily_usage.observed_at <= EXCLUDED.observed_at",
                [(provider, account_id, day, tokens, observed_at) for day, tokens in sorted(daily.items())],
            )
            return {**self._read(db, provider, account_id), "status": "ok"}
