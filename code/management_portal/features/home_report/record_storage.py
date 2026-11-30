"""home_report-owned current and retained records; physical storage shares Resource TX.

The owner preserves unknown JSON and original revisions. Import runs only in an
explicit offline restore transaction. Normal reads never migrate old records.
"""
TABLES = {'report': 'report_records', 'report_origin': 'report_origin_records', 'report_explanation': 'report_explanation_records'}
PRIVATE_KINDS = frozenset(['report_origin', 'report_explanation'])


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Owner record must be an object')


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    for kind,table in TABLES.items():
        connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{table} (
            collection TEXT NOT NULL CHECK(collection='{kind}'),
            document_id TEXT NOT NULL, revision BIGINT NOT NULL,
            document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
            PRIMARY KEY(collection,document_id))""")
        connection.execute(f'CREATE INDEX IF NOT EXISTS {table}_revision_idx ON {s}.{table}(revision)')
        if kind in {'article','report'}:
            from management_common.directory.dependencies import guard_new_table
            from management_portal.resources.registry_directory_records import GUARD_CONDITION
            guard_new_table(connection,table=f'{s}.{table}',kind='resource',
                key="collection || ':' || {row}.document_id",watched=['collection','document_id','document_json'],
                condition=GUARD_CONDITION)


def restore(connection, resource_schema):
    from management_portal.resources.registry_import import import_registrations
    initialize(connection,resource_schema)
    return sum(import_registrations(connection,resource_schema,table,[kind],
        'Restored home_report owner facts disagree') for kind,table in sorted(TABLES.items()))


def excluded_from_release(schema,table,row):
    if schema != 'resource_registry':
        return False
    kind=row.get('collection') if table=='registry_documents' else next((k for k,v in TABLES.items() if v==table),None)
    return kind in PRIVATE_KINDS


OWNER = {'tables': TABLES, 'initialize': initialize, 'validate': validate}


def selected_rows(source,selected_ids):
    return {('resource_registry', TABLES['report']): source.rows(
        'resource_registry',TABLES['report'],predicates={'document_id':selected_ids})}
