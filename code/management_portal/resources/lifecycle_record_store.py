"""Resource-owned project registration and change notifications."""
from .registry_import import RegistrationRecords

TABLES = {
    'project_registry': 'project_registration_records',
}
KINDS = tuple(TABLES)


def validate(document):
    if not isinstance(document, dict):
        raise ValueError('Resource lifecycle record must be an object')


def initialize_collection(connection, schema, kind):
    """Install one owned table in the explicit per-collection transfer window."""
    _records.initialize_table(connection, schema, TABLES[kind])


def after_table(connection, schema, table):
    if table == TABLES["project_registry"]:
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


_records = RegistrationRecords(
    TABLES, "", frozenset(), "Restored Resource lifecycle facts disagree", after_table=after_table,
)
initialize = _records.initialize
import_restored = _records.restore
