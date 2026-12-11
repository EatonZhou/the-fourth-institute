"""Account login sessions, observations and host lock paths."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import lru_cache
import hashlib

from management_common.clock import utc_now as now
from management_common.instance.manifest import instance_runtime_root
from management_common.portal.database import portal_database, portal_database_url
from management_common.runtime_configuration import configuration
from .paths import validate_account_id


ACTIVE = ("pending", "awaiting_user")
LOGIN_SECONDS = 900



def _session_values(row):
    return {"state": row["session_state"], **{key: row[key] for key in (
        "account_id", "verification_code", "verification_url", "error", "started_at",
        "expires_at", "updated_at", "hook_state"
    )}}


def _public(row):
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in _session_values(row).items()}


class LoginSessionStore:
    def __init__(self, database=None):
        self.database = database or portal_database(schema="execution_accounts")

    def install(self):
        with self.database.install_schema() as c:
            c.execute("""CREATE TABLE IF NOT EXISTS login_states (
                account_id TEXT PRIMARY KEY, state TEXT, observed_at TIMESTAMPTZ,
                session_state TEXT, verification_code TEXT NOT NULL DEFAULT '',
                verification_url TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT '',
                started_at TIMESTAMPTZ, expires_at TIMESTAMPTZ, updated_at TIMESTAMPTZ,
                hook_state TEXT NOT NULL DEFAULT '')""")

    @contextmanager
    def connection(self):
        with self.database.connect() as c:
            yield c

    def get(self, account_id):
        return self.login_snapshot(account_id)["session"]

    def login_snapshot(self, account_id):
        with self.database.read_current() as c:
            row = c.execute("SELECT * FROM login_states WHERE account_id=%s", (account_id,)).fetchone()
        if row and row["session_state"] in ACTIVE and row["expires_at"] <= now():
            row = {**row, "session_state": "expired", "verification_code": "", "verification_url": "",
                   "error": "登录已过期，请重新开始", "updated_at": row["expires_at"]}
        return {"session": _public(row) if row and row["session_state"] else None,
                "login_state": (row["state"] if row else None) or "unavailable"}

    def begin(self, account_id, *, expires_seconds=LOGIN_SECONDS):
        # Caller holds the host-wide account lock for the complete subprocess lifetime.
        started = now()
        with self.connection() as c:
            row = c.execute("INSERT INTO login_states(account_id,session_state,started_at,expires_at,updated_at) "
                            "VALUES(%s,'pending',%s,%s,%s) ON CONFLICT(account_id) DO UPDATE SET "
                            "session_state='pending',verification_code='',verification_url='',error='',hook_state='', "
                            "started_at=EXCLUDED.started_at,expires_at=EXCLUDED.expires_at,updated_at=EXCLUDED.updated_at "
                            "RETURNING *", (account_id, started, started + timedelta(seconds=expires_seconds), started)).fetchone()
            return _public(row)

    def transition(self, session, state, *, code="", url="", error="", hook_provider=""):
        if state not in {*ACTIVE, "succeeded", "failed", "expired"}:
            raise ValueError("Invalid login session state")
        if state not in ACTIVE:
            code = url = ""
        with self.connection() as c:
            changed = bool(c.execute("UPDATE login_states SET session_state=%s,verification_code=%s,verification_url=%s,error=%s,updated_at=%s "
                                  "WHERE account_id=%s AND started_at=%s AND session_state IN ('pending','awaiting_user') AND expires_at>%s",
                                  (state, code, url, error, now(), session["account_id"], session["started_at"], now())).rowcount)
            if changed and state == "succeeded":
                self._observe(c, session["account_id"], "logged_in", now())
                if hook_provider:
                    from ..durable_tasks import enqueue_login
                    enqueue_login(c, session, hook_provider)
                    c.execute("UPDATE login_states SET hook_state='pending' WHERE account_id=%s",
                              (session["account_id"],))
            return changed

    def login_state(self, account_id, *, default="logged_out"):
        with self.database.read_current() as c:
            row = c.execute("SELECT state FROM login_states WHERE account_id=%s AND state IS NOT NULL", (account_id,)).fetchone()
            return row["state"] if row else default

    def login_states(self, account_ids):
        identifiers = list(dict.fromkeys(account_ids))
        if not identifiers:
            return {}
        with self.database.read_current() as c:
            return {row["account_id"]: row["state"] for row in c.execute(
                "SELECT account_id,state FROM login_states WHERE account_id=ANY(%s) AND state IS NOT NULL",
                (identifiers,),
            ).fetchall()}

    def observe(self, account_id, state, *, observed_at=None):
        if state not in {"logged_in", "login_expired", "logged_out"}:
            raise ValueError("Invalid login state")
        observed_at = observed_at or now()
        with self.connection() as c:
            self._observe(c, account_id, state, observed_at)

    @staticmethod
    def _observe(connection, account_id, state, observed_at):
        # Equal-time state changes remain valid; exact replays need no new row version.
        connection.execute("INSERT INTO login_states(account_id,state,observed_at) VALUES(%s,%s,%s) "
                           "ON CONFLICT(account_id) DO UPDATE SET state=EXCLUDED.state,observed_at=EXCLUDED.observed_at "
                           "WHERE (login_states.observed_at IS NULL OR login_states.observed_at<=EXCLUDED.observed_at) "
                           "AND (login_states.state IS DISTINCT FROM EXCLUDED.state "
                           "OR login_states.observed_at IS DISTINCT FROM EXCLUDED.observed_at)",
                           (account_id, state, observed_at))

    def remove(self, account_id):
        with self.connection() as c:
            c.execute("DELETE FROM login_states WHERE account_id=%s", (account_id,))


@lru_cache(maxsize=8)
def _login_store(dsn, namespace):
    return LoginSessionStore()


def login_store():
    return _login_store(portal_database_url(), configuration().database_namespace)


def _session_paths(account_id):
    validate_account_id(account_id)
    root = instance_runtime_root() / "login"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = hashlib.sha256(account_id.encode()).hexdigest()[:16]
    return root / f"{digest}.lock", root / f"{digest}.sock"
