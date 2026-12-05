"""Resource-owned project registration and separate lifecycle journals.

Each contract has its own table. Journals retain original actors, cursors and
unknown history; they are not recomputed from the current identity.
"""
TABLES = {
    'project_registry': 'project_registration_records',
    'knowledge_moves': 'knowledge_move_records',
}
KINDS = tuple(TABLES)
PRIVATE_KINDS = frozenset(KINDS) - {'project_registry'}


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Resource lifecycle record must be an object')


def initialize(connection, schema):
    for kind in TABLES:
        initialize_collection(connection, schema, kind)


def initialize_collection(connection, schema, kind):
    """Install one owned table in the explicit per-collection transfer window."""
    table = TABLES[kind]
    s = '"' + schema.replace('"', '""') + '"'
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {s}.{table} (
        collection TEXT NOT NULL CHECK(collection='{kind}'),
        document_id TEXT NOT NULL, revision BIGINT NOT NULL,
        document_json JSONB NOT NULL CHECK(jsonb_typeof(document_json)='object'),
        PRIMARY KEY(collection,document_id))""")
    connection.execute(f'CREATE INDEX IF NOT EXISTS {table}_revision_idx ON {s}.{table}(revision)')
    if kind == 'project_registry':
        install_project_notifications(connection, schema)


def install_project_notifications(connection, schema):
    from management_common.state.registry import StateDeclaration, install_notifications
    from .state_declaration import PROJECT_HINT
    from psycopg import sql
    install_notifications(connection, (StateDeclaration("resource", notifications=(PROJECT_HINT,)),))
    function = sql.Identifier(schema, "project_registration_changed")
    connection.execute(sql.SQL("""CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql
        SET search_path TO {} AS $$
        BEGIN
          IF OLD.document_id IS DISTINCT FROM 'projects' AND NEW.document_id IS DISTINCT FROM 'projects' THEN
            RETURN NULL;
          END IF;
          PERFORM state_notify(TG_TABLE_SCHEMA,'project',coalesce(a.id,b.id)) FROM
            (SELECT item->>'id' id,item FROM jsonb_array_elements(
              CASE WHEN OLD.document_id='projects' THEN OLD.document_json->'projects' END) item) a
            FULL JOIN (SELECT item->>'id' id,item FROM jsonb_array_elements(
              CASE WHEN NEW.document_id='projects' THEN NEW.document_json->'projects' END) item) b USING(id)
            WHERE a.item IS DISTINCT FROM b.item;
          RETURN NULL;
        END $$""").format(function, sql.Identifier(schema)))
    connection.execute(sql.SQL("CREATE OR REPLACE TRIGGER project_registration_changed "
        "AFTER INSERT OR UPDATE OR DELETE ON {} FOR EACH ROW EXECUTE FUNCTION {}()").format(
            sql.Identifier(schema, TABLES["project_registry"]), function))


def import_restored(connection, schema):
    """Offline import only, preserving each original JSON and revision."""
    from .registry_import import import_registrations
    initialize(connection, schema)
    return sum(import_registrations(connection,schema,table,[kind],
        'Restored Resource lifecycle facts disagree') for kind,table in sorted(TABLES.items()))
