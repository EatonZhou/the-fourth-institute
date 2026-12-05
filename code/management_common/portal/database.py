from __future__ import annotations
from management_common.runtime_configuration import configuration

import re

from ..postgres.database import PostgresDatabase


_IDENTIFIER_PART = re.compile(r"[^a-z0-9_]+")


def portal_database_url() -> str:
    """Return the required unified Portal PostgreSQL endpoint."""

    dsn = str(configuration().database_url or "").strip()
    if not dsn:
        from ..secret_environment import secret_environment
        try:
            dsn = secret_environment(configuration().manifest, "postgres.env").get("PORTAL_DATABASE_URL", "")
        except FileNotFoundError:
            raise RuntimeError("Instance secrets/postgres.env requires its database endpoint") from None
        if not dsn:
            raise RuntimeError("Instance secrets/postgres.env requires its database endpoint")
    return dsn


def _database_schema(schema: str, *, namespace: str | None = None) -> str:
    if namespace is None:
        namespace = configuration().database_namespace
    namespace = namespace.strip().lower()
    clean_schema = _IDENTIFIER_PART.sub("_", schema.lower()).strip("_")
    clean_namespace = _IDENTIFIER_PART.sub("_", namespace).strip("_")
    if not clean_schema or namespace and not clean_namespace:
        raise ValueError("Portal database namespace and schema must contain letters")
    combined = (
        f"{clean_namespace}_{clean_schema}" if clean_namespace else clean_schema
    )
    if len(combined) > 63:
        raise ValueError("Portal database namespace is too long")
    return combined


def portal_database(
    *,
    schema: str,
    transaction_owner: str = "",
    min_size: int | None = None,
    max_size: int | None = None,
) -> PostgresDatabase:
    """Open the PostgreSQL transaction boundary for one Portal schema."""

    selected_max = int(
        configuration().postgres_domain_pool_size
    ) if max_size is None else max_size
    return PostgresDatabase(
        portal_database_url(),
        schema=_database_schema(schema),
        transaction_owner=transaction_owner,
        min_size=min_size,
        max_size=selected_max,
    )
