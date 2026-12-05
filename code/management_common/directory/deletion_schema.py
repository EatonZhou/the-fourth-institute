"""Canonical storage for directory deletion claims."""
from psycopg import sql


def initialize_owned_deletion_schema(connection, schema):
    """Install fresh state or reopen a migrated/raw-restored current database."""
    table = sql.Identifier(schema, 'claims')
    connection.execute(sql.SQL('CREATE TABLE IF NOT EXISTS {} (claim_id TEXT PRIMARY KEY, location TEXT NOT NULL, '
                              'identity JSONB NOT NULL, parent_identity JSONB NOT NULL, private_name TEXT NOT NULL, '
                              'private_identity JSONB, finished BOOLEAN NOT NULL DEFAULT FALSE)').format(table))
