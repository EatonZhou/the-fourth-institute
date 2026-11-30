"""Shared test fixtures for paper entry idempotency."""

from management_common.portal.database import portal_database


def intents():
    db = portal_database(schema='directory_lifecycle')
    with db.read() as conn:
        return [dict(row) for row in conn.execute(
            f'SELECT * FROM "{db.schema}".resource_creations'
        ).fetchall()]
