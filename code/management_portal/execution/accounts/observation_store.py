"""Account refresh evidence, independent of Home presentation caches.

Consecutive equivalent readings share an observation interval. The last observation per
account is also the restart snapshot.
checked_at is not a new Provider observation: each window keeps its source time.
No raw adapter responses, credentials, exception messages or model catalogs enter
this store. History is not exposed through an unauthenticated web endpoint.
"""
from management_common.clock import utc_now
from contextlib import contextmanager
from datetime import timedelta
import math

from management_common.portal.database import portal_database
from management_common.database.time import instant, iso_time
from management_common.json_columns import json_text, json_value


READING_EXPIRES_SECONDS = 8 * 3600
HISTORY_DAYS = 30
PRUNE_BATCH_SIZE = 512


FIELDS = {
    'root': ('status', 'checked_at', 'error_code', 'error_kind', 'quota_request_sent', 'login_observation', 'login_observed_at'),
    'window': ('id', 'label', 'source', 'status', 'quota_group', 'remaining_percent',
               'used_percent', 'window_duration_mins', 'resets_at', 'observed_at', 'stale',
               'reset_time_semantics', 'reset_time_precision_seconds'),
    'balance': ('status', 'amount', 'currency', 'metric_kind', 'updated_at', 'stale'),
    'credits': ('balance', 'has_credits', 'unlimited', 'observed_at', 'stale'),
}


def _fields(value, keys):
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key in keys if key in value and (
        value[key] is None or isinstance(value[key], (str, bool, int))
        or isinstance(value[key], float) and math.isfinite(value[key]))}


def evidence(sample):
    result = _fields(sample, FIELDS['root'])
    result['rate_limits'] = [_fields(w, FIELDS['window']) for w in sample.get('rate_limits') or []
                             if isinstance(w, dict)]
    for key in ('balance', 'credits'):
        if isinstance(sample.get(key), dict):
            result[key] = _fields(sample[key], FIELDS[key])
    cards = sample.get('refresh_cards')
    if isinstance(cards, dict):
        result['refresh_cards'] = _fields(cards, ('status', 'available_count', 'source', 'observed_at', 'stale', 'basis'))
        result['refresh_cards']['cards'] = ([_fields(c, ('id', 'resetType', 'status', 'grantedAt', 'startsAt', 'expiresAt', 'title', 'description', 'remaining_count'))
                                            for c in cards['cards'] if isinstance(c, dict)]
                                           if isinstance(cards.get('cards'), list) else None)
    if sample.get('status') == 'unavailable' and sample.get('error_code') != 'quota_reset_not_advanced':
        for item in [*result['rate_limits'], result.get('balance'), result.get('credits')]:
            if isinstance(item, dict):
                item['stale'] = True
    return result


def merge_windows(sample, previous, *, now):
    """An omitted window is not a new reading. Keep its source time until reset."""
    windows = list(sample.get('rate_limits') or [])
    positions = {w.get('id'): index for index, w in enumerate(windows)}
    for window in previous.get('rate_limits') or []:
        reset = window.get('resets_at')
        if type(reset) not in (int, float) or not math.isfinite(reset) or reset <= now:
            continue
        cached = {**window, 'stale': bool(window.get('stale')) or sample.get('status') == 'unavailable'}
        index = positions.get(window.get('id'))
        if index is None:
            positions[window.get('id')] = len(windows)
            windows.append(cached)
        elif type(window.get('remaining_percent')) in (int, float) and all(
                windows[index].get(key) is None for key in ('observed_at', 'remaining_percent', 'resets_at')):
            # An undated presentation placeholder cannot replace a dated reading.
            windows[index] = cached
    result = {**sample, 'rate_limits': windows}
    cards = sample.get('refresh_cards') or {}
    old_cards = previous.get('refresh_cards') or {}
    if cards.get('status') != 'observed' and old_cards.get('status') == 'observed':
        result['refresh_cards'] = {**old_cards, 'stale': True}
    return result


# Ignore observation times for equality. Reset, grant and expiry times describe
# the quota itself and remain significant. Preserve array ordering.
SAMPLE_VALUE_SQL = """CREATE OR REPLACE FUNCTION observation_value(sample jsonb)
RETURNS jsonb LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT (sample - ARRAY['checked_at','login_observed_at','rate_limits','balance','credits','refresh_cards'])
 || jsonb_build_object('rate_limits', coalesce((SELECT jsonb_agg(w-'observed_at' ORDER BY n)
      FROM jsonb_array_elements(sample->'rate_limits') WITH ORDINALITY AS x(w,n)), '[]'::jsonb))
 || jsonb_strip_nulls(jsonb_build_object(
     'balance',(sample->'balance')-'updated_at', 'credits',(sample->'credits')-'observed_at',
     'refresh_cards',(sample->'refresh_cards')-'observed_at'))
$$"""


class AccountObservationStore:
    def __init__(self):
        self.database = portal_database(schema='execution_account_observations')

    def install(self):
        with self.database.install_schema() as c:
            c.execute(SAMPLE_VALUE_SQL)
            c.execute('''CREATE TABLE IF NOT EXISTS observations (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                provider TEXT NOT NULL, account_id TEXT NOT NULL,
                started_at TIMESTAMPTZ NOT NULL, finished_at TIMESTAMPTZ NOT NULL,
                forced BOOLEAN NOT NULL, sample JSONB NOT NULL
            )''')
            c.execute('''CREATE INDEX IF NOT EXISTS observations_account_time
                ON observations(provider, account_id, finished_at, id)''')
            c.execute('''CREATE TABLE IF NOT EXISTS read_state (
                provider TEXT NOT NULL, account_id TEXT NOT NULL,
                attempted_at DOUBLE PRECISION, success_at DOUBLE PRECISION,
                sample JSONB NOT NULL DEFAULT '{}',
                profile_attempted_at DOUBLE PRECISION,
                profile JSONB NOT NULL DEFAULT '{}',
                PRIMARY KEY(provider, account_id))''')
            c.execute("CREATE INDEX IF NOT EXISTS observations_expiry ON observations(finished_at, id)")

    @contextmanager
    def connection(self):
        with self.database.connect() as c:
            c.execute("SET LOCAL lock_timeout = '1s'")
            c.execute("SET LOCAL statement_timeout = '2s'")
            yield c

    def append(self, provider, account_id, sample, *, started_at, finished_at, forced=False):
        with self.connection() as c:
            # Serialize the empty-history case as well as appends to an existing interval.
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':observation:' || %s,0))",
                      (provider + ':' + account_id,))
            value = json_text(evidence(sample))
            row = c.execute("""UPDATE observations o SET started_at=least(started_at,%s), finished_at=%s, sample=%s::jsonb
                WHERE id=(SELECT id FROM observations WHERE provider=%s AND account_id=%s
                          ORDER BY finished_at DESC,id DESC LIMIT 1)
                  AND finished_at <= %s AND forced=%s
                  AND observation_value(o.sample)=observation_value(%s::jsonb)
                RETURNING id""",
                (instant(started_at), instant(finished_at), value, provider, account_id, instant(finished_at), bool(forced), value)).fetchone()
            if row:
                return row['id']
            return c.execute('''INSERT INTO observations
                (provider,account_id,started_at,finished_at,forced,sample)
                VALUES(%s,%s,%s,%s,%s,%s) RETURNING id''',
                (provider, account_id, instant(started_at), instant(finished_at), bool(forced),
                 value)).fetchone()['id']

    def prune_history(self, *, now):
        """Expire bounded batches. Return whether another batch might be ready."""
        cutoff = instant(now) - timedelta(days=HISTORY_DAYS)
        with self.connection() as c:
            # restore_sample also uses the latest passive or failed observation,
            # which need not be present in read_state's last successful sample.
            removed = c.execute(
                """DELETE FROM observations WHERE id IN (
                    SELECT old.id FROM observations old
                    WHERE old.finished_at < %s AND EXISTS (
                        SELECT 1 FROM observations newer
                        WHERE newer.provider=old.provider AND newer.account_id=old.account_id
                          AND (newer.finished_at,newer.id) > (old.finished_at,old.id))
                    ORDER BY old.finished_at,old.id LIMIT %s FOR UPDATE OF old SKIP LOCKED)""",
                (cutoff, PRUNE_BATCH_SIZE),
            ).rowcount
        return removed == PRUNE_BATCH_SIZE

    def state(self, provider, account_id):
        with self.connection() as c:
            row = c.execute('SELECT * FROM read_state WHERE provider=%s AND account_id=%s',
                            (provider, account_id)).fetchone()
        return {**dict(row), 'sample': json_value(row['sample']),
                'profile': json_value(row['profile'])} if row else {}

    def restore_sample(self, provider, account_id, *, now):
        """Replay persisted refresh evidence, including passive and omitted pools.

        Read the newest observation of each window before checking expiry, so
        an older cycle can never be resurrected over a newer expired one.
        """
        with self.connection() as c:
            last = c.execute('''SELECT sample FROM observations
                WHERE provider=%s AND account_id=%s ORDER BY finished_at DESC,id DESC LIMIT 1''',
                (provider, account_id)).fetchone()
            rows = c.execute('''SELECT DISTINCT ON (w->>'id') w AS window
                FROM observations o CROSS JOIN LATERAL jsonb_array_elements(o.sample->'rate_limits') w
                WHERE provider=%s AND account_id=%s AND finished_at >= %s AND w->>'id' IS NOT NULL
                ORDER BY w->>'id',finished_at DESC,o.id DESC''',
                (provider, account_id, instant(now - 8 * 86400))).fetchall()
        latest = json_value(last['sample']) if last else {}
        windows = [json_value(row['window']) for row in rows]
        # All replayed windows pass the expiry check; even a latest old sample
        # must not make an expired model pool appear current after a restart.
        # Full buckets may have no reset date. Restore only those actually
        # present in the latest sample, within the normal reading lifetime.
        undated = [w for w in latest.get('rate_limits') or []
                   if w.get('resets_at') is None and type(w.get('observed_at')) in (int, float)
                   and 0 <= now - w['observed_at'] < READING_EXPIRES_SECONDS]
        return merge_windows({**latest, 'rate_limits': undated}, {'rate_limits': windows}, now=now)

    def claim(self, provider, account_id, *, now, interval, profile=False):
        # Atomic across processes and deployments. A failed request still uses
        # its slot; the Provider is never called if persistence is unavailable.
        column = 'profile_attempted_at' if profile else 'attempted_at'
        # Daily tier work uses a local calendar day, not a sliding 24-hour
        # cooldown: a few seconds of runtime jitter must not skip tomorrow.
        eligible = ('floor((read_state.profile_attempted_at+28800)/86400) < floor((%s+28800)/86400)'
                    if profile else f'read_state.{column} <= %s')
        with self.connection() as c:
            row = c.execute(f'''INSERT INTO read_state(provider,account_id,{column})
                VALUES(%s,%s,%s) ON CONFLICT(provider,account_id) DO UPDATE
                SET {column}=EXCLUDED.{column}
                WHERE read_state.{column} IS NULL OR {eligible}
                RETURNING {column}''', (provider, account_id, now, now if profile else now - interval)).fetchone()
        return row is not None

    def save_success(self, provider, account_id, sample, *, now):
        with self.connection() as c:
            c.execute('''UPDATE read_state SET success_at=%s,sample=%s
                WHERE provider=%s AND account_id=%s''',
                (now, json_text(evidence(sample)), provider, account_id))

    def release_unsent(self, provider, account_id, *, attempted_at, previous_attempt):
        """Roll back only our own reservation; never erase a newer caller's slot."""
        with self.connection() as c:
            row = c.execute('''UPDATE read_state SET attempted_at=%s
                WHERE provider=%s AND account_id=%s AND attempted_at=%s RETURNING account_id''',
                (previous_attempt, provider, account_id, attempted_at)).fetchone()
        return row is not None

    def profiles(self, account_ids):
        if not account_ids:
            return {}
        with self.connection() as c:
            rows = c.execute('SELECT account_id,profile FROM read_state WHERE account_id=ANY(%s)',
                             (list(account_ids),)).fetchall()
        return {row['account_id']: json_value(row['profile']) for row in rows}

    def save_profile(self, provider, account_id, profile):
        failed = bool(profile.get('stale')) or profile.get('status') != 'observed'
        with self.connection() as c:
            c.execute('''UPDATE read_state SET profile=%s,
                profile_attempted_at=CASE WHEN %s THEN NULL ELSE profile_attempted_at END
                WHERE provider=%s AND account_id=%s''',
                      (json_text(profile), failed, provider, account_id))
    def read(self, provider, account_id, *, since, until=None, after_id=0, limit=1000):
        if type(limit) is not int or not 1 <= limit <= 1000 or type(after_id) is not int or after_id < 0:
            raise ValueError('Invalid history page')
        start = instant(since)
        end = instant(until or utc_now())
        if start is None or end is None or start >= end:
            raise ValueError('Invalid history interval')
        with self.connection() as c:
            rows = c.execute('''SELECT id,provider,account_id,started_at,finished_at,forced,sample
                FROM observations WHERE provider=%s AND account_id=%s
                AND finished_at >= %s AND finished_at < %s AND id > %s ORDER BY id LIMIT %s''',
                (provider, account_id, start, end, after_id, limit)).fetchall()
        return [{**dict(row), 'started_at': iso_time(row['started_at']),
                 'finished_at': iso_time(row['finished_at']), 'sample': json_value(row['sample'])}
                for row in rows]
