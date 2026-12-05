"""Serialize a principal's multi-transaction registration and folder effects."""
import hashlib

from management_common.portal.database import portal_database


def principal_lock(kind, principal):
    database = portal_database(schema="society")
    digest = hashlib.sha256(f"{database.schema}:{kind}:{principal}".encode()).digest()
    return database.advisory_lock(int.from_bytes(digest[:8], "big", signed=True))
