"""Instruction receipts partitioned by their writing service."""
from psycopg import sql
from management_common.state.registry import StateDeclaration, Table

from management_common.portal.database import _database_schema


TABLE = "instruction_executions"
PROJECTION_PENDING_CODE = "instruction.projection_pending"
SERVICE_SCHEMAS = {
    "society": "society",
    "resource": "resource_instructions",
    "execution": "execution_instructions",
    "installation": "distribution_installation",
    "web": "web_instructions",
}
RECEIPTS = StateDeclaration(
    "instruction_receipts",
    tables=tuple(Table(f"{schema}.instruction_executions", "history", "clear")
                 for schema in ("instruction_receipts", *SERVICE_SCHEMAS.values())),
)

RELATIONS = {
    TABLE: ("instruction_id", """instruction_id TEXT NOT NULL, instruction TEXT NOT NULL,
        scope_kind TEXT NOT NULL, scope_id TEXT NOT NULL, caller TEXT NOT NULL, entry TEXT NOT NULL,
        request_key TEXT NOT NULL, fingerprint TEXT NOT NULL, status TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
        references_json JSONB COMPRESSION lz4 NOT NULL, error_json JSONB NOT NULL, recovery_key TEXT NOT NULL DEFAULT ''"""),
}


def create_schema(connection, *, schema_name=_database_schema):
    """Install the receipt relations at owner startup. DML uses only the owner's leaf."""
    schema = connection.execute("SELECT current_schema()").fetchone()[0]
    service = next((key for key, name in SERVICE_SCHEMAS.items() if schema_name(name) == schema), None)
    if service:
        parent_schema = schema_name("instruction_receipts")
        connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                           ("portal:schema:" + parent_schema,))
        connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(parent_schema)))
    for table, (key, columns) in RELATIONS.items():
        if service:
            _install_partition(connection, parent_schema, schema, service, table, key, columns)
        else:
            # A separately provisioned store (e.g. an isolated database instance) owns its own receipts.
            connection.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns}, PRIMARY KEY ({key}))")
    connection.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {TABLE}_request_idx "
        f"ON {TABLE}(caller, instruction, request_key) WHERE request_key <> ''"
    )
    if service == "society":
        connection.execute(f"CREATE INDEX IF NOT EXISTS instruction_route_receipts_idx ON {TABLE}(recovery_key,request_key) "
                           "WHERE instruction='DeliverMessage' AND recovery_key<>''")
    if service != "execution":
        connection.execute(
            f"CREATE INDEX IF NOT EXISTS {TABLE}_scope_idx "
            f"ON {TABLE}(scope_kind, scope_id, updated_at)"
        )
    connection.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_expiry_idx ON {TABLE}(updated_at,instruction_id) "
                       "WHERE recovery_key='' AND status IN ('committed','failed')")
    # Pending projections are a handful of rows among hundreds of thousands;
    # the partial index keeps the maintenance read off the primary-key scan.
    connection.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_pending_idx ON {TABLE}(instruction_id) "
                       f"WHERE (error_json ->> 'code') = '{PROJECTION_PENDING_CODE}'")
    connection.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_expired_idx ON {TABLE}(updated_at) WHERE status='expired'")
    connection.execute(f"CREATE INDEX IF NOT EXISTS {TABLE}_executing_idx ON {TABLE}(instruction_id) WHERE status='executing'")


def _install_partition(connection, parent_schema, schema, service, table, key, columns):
    parent = sql.Identifier(parent_schema, table)
    leaf = sql.Identifier(schema, table)
    connection.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({}, service TEXT NOT NULL) "
                               "PARTITION BY LIST (service)").format(parent, sql.SQL(columns)))
    row = connection.execute("""
        SELECT pg_get_expr(c.relpartbound, c.oid), p.inhparent = to_regclass(%s) AS attached
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          LEFT JOIN pg_inherits p ON p.inhrelid = c.oid
         WHERE n.nspname = %s AND c.relname = %s
    """, (f"{parent_schema}.{table}", schema, table)).fetchone()
    if row is None:
        connection.execute(sql.SQL("CREATE TABLE {} PARTITION OF {} "
                                   "(service DEFAULT {}, PRIMARY KEY ({})) FOR VALUES IN ({})")
                           .format(leaf, parent, sql.Literal(service), sql.Identifier(key), sql.Literal(service)))
    elif row[1] is not None:
        if not row[1] or row[0] != f"FOR VALUES IN ('{service}')":
            raise RuntimeError(f"Unexpected partition assignment for {schema}.{table}")
    else:
        # Historical portable archives contain empty receipt tables. Keep their OIDs, grants and indexes.
        connection.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(leaf))
        if connection.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(leaf)).fetchone():
            raise RuntimeError(f"Prepare the existing {schema}.{table} receipt partition before startup")
        # An archive taken during online preparation already has the service column.
        connection.execute(sql.SQL("ALTER TABLE {} ADD COLUMN IF NOT EXISTS service TEXT NOT NULL DEFAULT {}")
                           .format(leaf, sql.Literal(service)))
        connection.execute(sql.SQL("ALTER TABLE {} ALTER COLUMN service SET DEFAULT {}, "
                                   "ALTER COLUMN service SET NOT NULL").format(leaf, sql.Literal(service)))
        connection.execute(sql.SQL("ALTER TABLE {} ATTACH PARTITION {} FOR VALUES IN ({})")
                           .format(parent, leaf, sql.Literal(service)))
