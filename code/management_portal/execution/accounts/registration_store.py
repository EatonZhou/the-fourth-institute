"""Storage and read model for registered execution accounts."""
from functools import lru_cache

from management_common.domain_database import DomainDatabase
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration


DDL = """
CREATE TABLE IF NOT EXISTS registrations (
    account_id TEXT PRIMARY KEY, provider TEXT NOT NULL, kind TEXT NOT NULL,
    route_id TEXT NOT NULL DEFAULT '', config JSONB NOT NULL DEFAULT '{}',
    directory_owner TEXT GENERATED ALWAYS AS
        (CASE WHEN config ? 'account_dir' THEN 'host'::text ELSE NULL::text END) STORED,
    max_concurrency INTEGER NOT NULL CHECK(max_concurrency > 0),
    enabled BOOLEAN NOT NULL DEFAULT TRUE, version INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL, created_by TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL, updated_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backend_roles (
    role TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES registrations(account_id),
    account_selection TEXT NOT NULL DEFAULT 'auto' CHECK(account_selection IN ('auto','fixed')),
    backend_priority JSONB NOT NULL DEFAULT '[]',
    model TEXT NOT NULL DEFAULT '', reasoning_effort TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL, created_at TIMESTAMPTZ NOT NULL, created_by TEXT NOT NULL,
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
            for key, value in dict(row).items() if key != "directory_origin"}


def registrations(provider=None):
    # Within a provider, owned login/service accounts list before api_profile
    # routes, so a later-added login account sits next to its siblings.
    with database().read() as c:
        rows = c.execute("SELECT * FROM registrations WHERE (%s::text IS NULL OR provider=%s) "
                         "ORDER BY kind='api_profile',created_at,account_id",
                         (provider, provider))
        return [_decode(row) for row in rows]


def registration(account_id):
    with database().read() as c:
        return _decode(c.execute("SELECT * FROM registrations WHERE account_id=%s", (account_id,)).fetchone())


def disabled_account_ids(account_ids):
    """Read only the disable flags needed by a caller's resolved accounts."""
    if not account_ids:
        return set()
    with database().read() as c:
        return {row["account_id"] for row in c.execute(
            "SELECT account_id FROM registrations WHERE account_id=ANY(%s) AND NOT enabled",
            (list(account_ids),),
        )}
