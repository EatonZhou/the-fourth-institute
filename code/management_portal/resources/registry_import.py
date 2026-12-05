"""Feature registration tables in the Resource transaction and their offline import."""
from collections.abc import Callable
from dataclasses import dataclass

from psycopg import sql

from management_common.database.identifiers import quote_identifier


def validate_record(document):
    if not isinstance(document, dict):
        raise ValueError('Owner record must be an object')


def create_record_table(connection, schema, kind, table, *, extra_column_sql='', revision_index=None):
    """Install the constraints for the collections that share this physical owner."""
    kinds = (kind,) if isinstance(kind, str) else tuple(kind)
    relation = f"{quote_identifier(schema)}.{quote_identifier(table)}"
    allowed = sql.SQL(", ").join(map(sql.Literal, kinds)).as_string()
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {relation} (
        collection TEXT NOT NULL CHECK(collection IN ({allowed})),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        {extra_column_sql}
        PRIMARY KEY(collection,document_id))""")
    name, columns = revision_index or (table + "_revision_idx", "revision")
    connection.execute(f"CREATE INDEX IF NOT EXISTS {quote_identifier(name)} ON {relation}({columns})")
    return relation


def record_collection(schema, table, row, tables):
    """Resolve an owner collection in a legacy or split-table snapshot."""
    if schema != 'resource_registry':
        return None
    kind = row.get("collection")
    if kind in tables and tables[kind] == table:
        return kind
    return next((kind for kind, relation in tables.items() if relation == table), None)


def restore_record_tables(connection, schema, tables, conflict_message):
    owners = {}
    for kind, table in tables.items():
        owners.setdefault(table, []).append(kind)
    return sum(import_registrations(connection, schema, table, kinds, conflict_message)
               for table, kinds in sorted(owners.items()))


@dataclass(frozen=True)
class RegistrationRecords:
    """One directory-backed registration collection with private auxiliary records."""
    tables: dict[str, str]
    primary: str
    private_kinds: frozenset[str]
    conflict_message: str

    extra_column_sql: str = ""
    revision_index: tuple[str, str] | None = None
    after_table: Callable | None = None

    def initialize_table(self, connection, schema, table):
        from management_common.directory.dependencies import guard_new_table
        from .registry_directory_records import GUARD_CONDITION

        kinds = [kind for kind, name in self.tables.items() if name == table]
        relation = create_record_table(connection, schema, kinds, table,
                                       extra_column_sql=self.extra_column_sql, revision_index=self.revision_index)
        if self.primary in kinds:
            guard_new_table(connection, table=relation, kind='resource',
                            key="collection || ':' || {row}.document_id",
                            watched=['collection', 'document_id', 'document_json'],
                            condition=GUARD_CONDITION)
        if self.after_table:
            self.after_table(connection, schema, table)

    def initialize(self, connection, schema):
        for table in dict.fromkeys(self.tables.values()):
            self.initialize_table(connection, schema, table)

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
    """Restores load rows directly into their declared owner tables."""
    relation = sql.Identifier(schema, table)
    if connection.execute(sql.SQL("SELECT 1 FROM {} WHERE NOT (collection=ANY(%s)) LIMIT 1").format(relation),
                          (list(collections),)).fetchone():
        raise ValueError(conflict_message)
    return 0
