"""Feature registration tables in the Resource transaction and their offline import."""
from dataclasses import dataclass


def validate_record(document):
    if not isinstance(document, dict):
        raise ValueError('Owner record must be an object')


def create_record_table(connection, schema, kind, table, *, extra_column_sql=''):
    """Install one declared owner table and its revision index. Extra DDL is static owner SQL."""
    quoted_schema = '"' + schema.replace('"', '""') + '"'
    relation = f'{quoted_schema}.{table}'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {relation} (
        collection TEXT NOT NULL CHECK(collection='{kind}'),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        {extra_column_sql}
        PRIMARY KEY(collection,document_id))""")
    connection.execute(f'CREATE INDEX IF NOT EXISTS {table}_revision_idx ON {relation}(revision)')
    return relation


def record_collection(schema, table, row, tables):
    """Resolve an owner collection in a legacy or split-table snapshot."""
    if schema != 'resource_registry':
        return None
    if table == 'registry_documents':
        return row.get('collection')
    return next((kind for kind, relation in tables.items() if relation == table), None)


def restore_record_tables(connection, schema, tables, conflict_message):
    return sum(import_registrations(connection, schema, table, [kind], conflict_message)
               for kind, table in sorted(tables.items()))


@dataclass(frozen=True)
class RegistrationRecords:
    """One directory-backed registration collection with private auxiliary records."""
    tables: dict[str, str]
    primary: str
    private_kinds: frozenset[str]
    conflict_message: str

    def initialize(self, connection, schema):
        from management_common.directory.dependencies import guard_new_table
        from .registry_directory_records import GUARD_CONDITION

        for kind, table in self.tables.items():
            relation = create_record_table(connection, schema, kind, table)
            if kind == self.primary:
                guard_new_table(connection, table=relation, kind='resource',
                                key="collection || ':' || {row}.document_id",
                                watched=['collection', 'document_id', 'document_json'],
                                condition=GUARD_CONDITION)

    def restore(self, connection, resource_schema):
        self.initialize(connection, resource_schema)
        return restore_record_tables(connection, resource_schema, self.tables, self.conflict_message)

    def excluded_from_release(self, schema, table, row):
        return record_collection(schema, table, row, self.tables) in self.private_kinds

    def selected_rows(self, source, selected_ids):
        table = self.tables[self.primary]
        return {('resource_registry', table): source.rows(
            'resource_registry', table, predicates={'document_id': selected_ids})}


def import_registrations(connection, schema, table, collections, conflict_message):
    """Explicit OFFLINE target installation after seed/backup restore.

    Accept matching duplicate representations only. Never invoked by a read,
    runtime storage installation, or online update. The caller rebuilds directory
    dependencies in this same installer transaction before starting services.
    """
    s = '"' + schema.replace('"', '""') + '"'
    for kind in sorted(collections):
        connection.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (schema+':registry:'+kind,))
    connection.execute(f'LOCK TABLE {s}.registry_documents, {s}.{table} IN SHARE ROW EXCLUSIVE MODE')
    from management_common.directory.dependencies import prepare_write
    prepare_write(connection)
    kinds = (list(collections),)
    conflict = connection.execute(f"""
        SELECT 1 FROM {s}.registry_documents source
        JOIN {s}.{table} target USING (collection, document_id)
        WHERE source.collection=ANY(%s) AND (source.revision, source.document_json)
            IS DISTINCT FROM (target.revision, target.document_json)
        LIMIT 1
    """, kinds).fetchone()
    if conflict:
        raise ValueError(conflict_message)
    connection.execute(f"""
        INSERT INTO {s}.{table}(collection, document_id, revision, document_json)
        SELECT collection, document_id, revision, document_json
        FROM {s}.registry_documents WHERE collection=ANY(%s)
        ON CONFLICT (collection, document_id) DO NOTHING
    """, kinds)
    return connection.execute(f'DELETE FROM {s}.registry_documents WHERE collection=ANY(%s)', kinds).rowcount
