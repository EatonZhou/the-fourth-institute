"""deliverable_archive-owned current and retained records; physical storage shares Resource TX.

The owner preserves unknown JSON and original revisions. Import runs only in an
explicit offline restore transaction. Normal reads never migrate old records.
"""
TABLES = {'deliverable': 'deliverable_records', 'deliverable_revisions': 'deliverable_revision_records'}
PRIVATE_KINDS = frozenset([])


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Owner record must be an object')


def initialize(connection, schema):
    s = '"' + schema.replace('"', '""') + '"'
    for kind,table in TABLES.items():
        parent = "resource_id TEXT GENERATED ALWAYS AS (split_part(document_id,'/',1)) STORED," if kind=='deliverable_revisions' else ''
        connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{table} (
            collection TEXT NOT NULL CHECK(collection='{kind}'),
            document_id TEXT NOT NULL, revision BIGINT NOT NULL,
            document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
            {parent}
            PRIMARY KEY(collection,document_id))""")
        connection.execute(f'CREATE INDEX IF NOT EXISTS {table}_revision_idx ON {s}.{table}(revision)')
        if kind=='deliverable_revisions':
            connection.execute(f'CREATE INDEX IF NOT EXISTS {table}_resource_idx ON {s}.{table}(resource_id)')


def restore(connection, resource_schema):
    from management_portal.resources.registry_import import import_registrations
    initialize(connection,resource_schema)
    return sum(import_registrations(connection,resource_schema,table,[kind],
        'Restored deliverable_archive owner facts disagree') for kind,table in sorted(TABLES.items()))


def excluded_from_release(schema,table,row):
    if schema != 'resource_registry':
        return False
    kind=row.get('collection') if table=='registry_documents' else next((k for k,v in TABLES.items() if v==table),None)
    if kind not in TABLES:
        return False
    # A selected release is not an author's complete private archive.
    doc=row.get('document_json') or {}
    if isinstance(doc,str):
        import json
        doc=json.loads(doc)
    return doc.get('status') not in {'published','withdrawn'}


OWNER = {'tables': TABLES, 'initialize': initialize, 'validate': validate}


def selected_rows(source,selected_ids):
    heads=source.rows('resource_registry',TABLES['deliverable'],predicates={'document_id':selected_ids})
    if any(excluded_from_release('resource_registry',TABLES['deliverable'],row) for row in heads):
        raise ValueError('A private or unrecognized Deliverable cannot be distributed')
    # Revision keys are exactly resource_id/positive_integer. Do not use fuzzy
    # prefixes or assume a head grant authorizes earlier drafts.
    selected={row['document_id'] for row in heads}
    versions=[]
    import re
    for row in source.rows('resource_registry',TABLES['deliverable_revisions'],predicates={'resource_id':selected}):
        parent,sep,number=row['document_id'].rpartition('/')
        if parent in selected and sep and re.fullmatch('[1-9][0-9]*',number):
            if not excluded_from_release('resource_registry',TABLES['deliverable_revisions'],row):
                versions.append({key:value for key,value in row.items() if key!='resource_id'})
    available={row['document_id'] for row in versions}
    if any(row['document_id']+'/'+str(row['document_json'].get('revision')) not in available for row in heads):
        raise ValueError('Selected Deliverable head has no public retained revision')
    return {('resource_registry',TABLES['deliverable']):heads,
            ('resource_registry',TABLES['deliverable_revisions']):versions}
