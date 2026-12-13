"""Storage and read model for registered execution accounts."""
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
from management_common.state.notifications import GenerationCache, generations

from management_common.domain_database import DomainDatabase
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration


DDL = """
CREATE TABLE IF NOT EXISTS registrations (
    account_id TEXT PRIMARY KEY, provider TEXT NOT NULL, kind TEXT NOT NULL,
    observed_default_efforts JSONB NOT NULL DEFAULT '{}',
    route_id TEXT NOT NULL DEFAULT '', config JSONB NOT NULL DEFAULT '{}',
    directory_owner TEXT GENERATED ALWAYS AS
        (CASE WHEN config ? 'account_dir' THEN 'host'::text ELSE NULL::text END) STORED,
    max_concurrency INTEGER NOT NULL CHECK(max_concurrency > 0),
    enabled BOOLEAN NOT NULL DEFAULT TRUE, version INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL, created_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL, updated_by TEXT NOT NULL
);
"""


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase("execution_accounts", "registrations", DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def _decode(row):
    if row is None:
        return None
    # Older database files may contain a generated compatibility column that
    # is outside the current registration contract.
    return {key: value.isoformat() if hasattr(value, "isoformat") else value
            for key, value in dict(row).items() if key not in {"directory_origin", "observed_default_efforts"}}


def needs_transaction_snapshot(owner):
    """A private write or a fixed MVCC snapshot must read its own catalog.

    A transaction with neither has the same visibility as a fresh committed
    reader. Check PostgreSQL itself so direct writes and savepoints count.
    """
    connection = owner.database._current_connection()
    if connection is None:
        return False
    row = connection.execute(
        "SELECT pg_current_xact_id_if_assigned() IS NOT NULL OR "
        "current_setting('transaction_isolation') NOT IN ('read committed','read uncommitted') AS private"
    ).fetchone()
    return row["private"]


def registrations(provider=None):
    # Within a provider, owned login/service accounts list before api_profile
    # routes, so a later-added login account sits next to its siblings.
    owner = database()
    db = owner.database

    def read():
        with owner.read() as c:
            rows = c.execute("SELECT * FROM registrations WHERE (%s::text IS NULL OR provider=%s) "
                             "ORDER BY kind='api_profile',created_at,account_id", (provider, provider))
            return [_decode(row) for row in rows]

    if needs_transaction_snapshot(owner):
        return read()
    value = _registrations_cache.read(("list", db.dsn, provider), (f"{db.schema}:account_catalog:*",),
                                      read, clock=generations(db.dsn))
    return deepcopy(value)



_registrations_cache = GenerationCache()


@contextmanager
def registration_write():
    owner = database()
    with owner.transaction("registrations") as connection:
        yield connection
        # LISTEN delivers asynchronously. The writing process must see the
        # committed account when it immediately resolves its route or home.
        owner.database.after_commit(_registrations_cache.clear, connection=connection)


def registration(account_id):
    owner = database()
    db = owner.database
    def read():
        with owner.read() as c:
            return _decode(c.execute("SELECT * FROM registrations WHERE account_id=%s", (account_id,)).fetchone())
    if needs_transaction_snapshot(owner):
        return read()
    key = f"{db.schema}:account_catalog:{account_id}"
    return deepcopy(_registrations_cache.read((db.dsn, account_id), (key,), read, clock=generations(db.dsn)))


def backend_registrations(account_ids):
    """Only the identity fields needed for mapping a batch to its billing backends."""
    wanted = list(dict.fromkeys(account_ids))
    if not wanted:
        return []
    if len(wanted) == 1:
        row = registration(wanted[0])
        return [row] if row else []
    with database().read() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT account_id, kind, jsonb_build_object('api_id',config->'api_id') AS config "
            "FROM registrations WHERE account_id=ANY(%s)", (wanted,),
        )]


def disabled_account_ids(account_ids):
    """Read only the disable flags needed by a caller's resolved accounts."""
    if not account_ids:
        return set()
    with database().read() as c:
        return {row["account_id"] for row in c.execute(
            "SELECT account_id FROM registrations WHERE account_id=ANY(%s) AND NOT enabled",
            (list(account_ids),),
        )}
