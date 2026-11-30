"""Retained Registry column setup without leaking schema changes to other cases.

:module: resources
"""
from contextlib import contextmanager
from psycopg import sql


@contextmanager
def retained_registry_column(registry, column_type):
    assert column_type in ('text', 'jsonb')
    table = sql.Identifier(registry.database.schema, 'registry_documents').as_string()
    type_query = ('SELECT format_type(atttypid,atttypmod) FROM pg_attribute '
                  "WHERE attrelid=%s::regclass AND attname='document_json'")
    index_query = ("SELECT indexdef FROM pg_indexes WHERE schemaname=%s "
                   "AND tablename='registry_documents' AND indexname='tool_key_unique'")
    trigger_query = (
        "SELECT tgname,tgenabled,pg_get_triggerdef(oid) AS trigger_definition,"
        "tgfoid,pg_get_functiondef(tgfoid) AS function_definition FROM pg_trigger "
        "WHERE tgrelid=%s::regclass AND NOT tgisinternal ORDER BY tgname")

    def change_column_type(connection, target_type):
        # ALTER changes a record field's SQL type, but a previously executed
        # PL/pgSQL trigger can retain the old field parameter type. A historical
        # database starts with the retained type; reconstruct that state without
        # disabling its guards or discarding any trigger behavior. Snapshot each
        # transition separately: a case may install a real guard inside the scope.
        triggers = [dict(row) for row in connection.execute(trigger_query, (table,)).fetchall()]
        connection.execute(f'ALTER TABLE {table} ALTER COLUMN document_json '
                           f'TYPE {target_type} USING document_json::{target_type}')
        for definition in dict.fromkeys(row['function_definition'] for row in triggers):
            connection.execute(definition)
        assert [dict(row) for row in connection.execute(trigger_query, (table,)).fetchall()] == triggers

    with registry.database.transaction() as connection:
        original = connection.execute(type_query, (table,)).fetchone()[0]
        assert original in ('text', 'jsonb')
        index = connection.execute(index_query, (registry.database.schema,)).fetchone()
        if index:
            connection.execute(sql.SQL('DROP INDEX {}').format(
                sql.Identifier(registry.database.schema, 'tool_key_unique')))
        change_column_type(connection, column_type)
        assert connection.execute(type_query, (table,)).fetchone()[0] == column_type
    try:
        yield
    finally:
        with registry.database.transaction() as connection:
            change_column_type(connection, original)
            if index:
                connection.execute(index['indexdef'])
            assert connection.execute(type_query, (table,)).fetchone()[0] == original
            assert connection.execute(index_query, (registry.database.schema,)).fetchone() == index
