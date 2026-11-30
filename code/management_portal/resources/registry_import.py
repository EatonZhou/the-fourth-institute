"""Offline import of current Resource registrations into their owning tables."""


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
