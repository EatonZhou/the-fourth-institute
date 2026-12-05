"""One owner trigger per source advances the snapshot bucket and emits committed hints."""
from dataclasses import replace

from psycopg import sql

from management_common.state.registry import Notification
from ..resident import storage as resident_storage


def sources():
    from .release_snapshot import _GRAPH_COLUMNS

    return {**dict.fromkeys(_GRAPH_COLUMNS, "graph"), "resident_creation_operations": "graph",
            "workspace_handoff_work": "runtime", "conversation_input_states": "runtime"}


# Changes to these sources also affect individual record/roster dependencies.
RECORD_HINTS = {
    "lineages": (("lineage", "lineage_id"), ("home_scheduled", "lineage_id")),
    "conversation_input_states": (("input_status", "resident_id"),),
    "residents": (("resident", "resident_id"),),
    "lineage_nodes": (("resident", "node_id"),),
    "families": (("family", "family_id"),),
    "family_residents": (("family", "family_id"), ("resident", "resident_id")),
}


def declarations():
    return tuple(
        Notification("society." + table, kind, column, maintained_by="snapshot_" + table,
                     update_trigger="snapshot_" + table + "_update")
        for table in sources()
        for kind, column in (("snapshot", None), *RECORD_HINTS.get(table, ()))
    )


def with_snapshot_sources(owner):
    """Shared source tables have one trigger even when several readers subscribe."""
    rules = (*declarations(),
             Notification("society.resident_sessions", "resident_session", "resident_id",
                          resident_storage.columns(resident_storage.DOMAIN_TABLES["resident_sessions"])),
             Notification("society.resident_workspace_bindings", "resident", "resident_id", ("workspace_id", "purpose")))
    by_subject = {(rule.table, rule.domain): rule for rule in (*owner.notifications, *rules)}
    return replace(owner, notifications=tuple(by_subject.values()))


def _homes(table, cols):
    # OLD and NEW can point to different owners. A cascaded DELETE may already
    # have removed its parent, whose own trigger also touches the former home.
    if "lineage_id" in cols or table in ("resident_creation_operations", "workspace_handoff_work"):
        homes = "SELECT unnest(ARRAY[OLD.lineage_id,NEW.lineage_id]) AS lineage_id"
    else:
        homes = ""
    if table in ("residents", "conversation_input_states", "lineage_nodes", "lineage_components"):
        key = "resident_id" if table in ("residents", "conversation_input_states") else "node_id"
        joins = [f"SELECT lineage_id FROM {owner} WHERE node_id=ANY(ARRAY[OLD.{key},NEW.{key}])"
                 for owner in ("lineage_nodes", "lineage_node_references")]
        return " UNION ".join(filter(None, (homes, *joins)))
    if homes:
        return homes
    key = cols[0]
    owner = {"edge_id": "lineage_edges", "function_block_id": "function_blocks",
             "family_id": "families"}[key]
    return f"SELECT lineage_id FROM {owner} WHERE {key}=ANY(ARRAY[OLD.{key},NEW.{key}])"


def install(connection, schema):
    from .release_snapshot import _GRAPH_COLUMNS
    from management_common.state.registry import StateDeclaration, install_notifications

    install_notifications(connection, (StateDeclaration("SocietyService", notifications=declarations()),))
    # All unqualified source/target names below belong to this schema, even
    # when the offline migration has a different search_path.
    connection.execute(sql.SQL("""CREATE TABLE IF NOT EXISTS {}.lineage_snapshot_versions(
        lineage_id text NOT NULL CONSTRAINT snapshot_lineage_fk REFERENCES {}.lineages ON DELETE CASCADE,
        domain text NOT NULL, bucket integer NOT NULL, version bigint NOT NULL,
        PRIMARY KEY(lineage_id,domain,bucket))""").format(sql.Identifier(schema), sql.Identifier(schema)))

    runtime_columns = {
        "resident_creation_operations": ("creation_key", "lineage_id", "operation_json"),
        "workspace_handoff_work": ("lineage_id", "edge_id", "kind", "progress_json"),
        "conversation_input_states": ("resident_id", "message_id", "state", "updated_at", "error_json"),
    }
    for table, domain in sources().items():
        cols = _GRAPH_COLUMNS.get(table, ())
        projected = cols or runtime_columns[table]
        observed = projected
        if table == "residents":
            observed = resident_storage.columns(resident_storage.DOMAIN_TABLES["residents"])
        elif table == "lineages":
            observed = (*projected, "runtime_revision")
        def differences(columns):
            return " OR ".join(f"OLD.{col} IS DISTINCT FROM NEW.{col}" for col in columns)
        hints = []
        for kind, key in RECORD_HINTS.get(table, ()):
            hint = f"""IF TG_OP <> 'INSERT' AND (TG_OP = 'DELETE' OR OLD.{key} IS DISTINCT FROM NEW.{key}) THEN
                PERFORM state_notify(TG_TABLE_SCHEMA,'{kind}',OLD.{key});
            END IF;
            IF TG_OP <> 'DELETE' THEN
                PERFORM state_notify(TG_TABLE_SCHEMA,'{kind}',NEW.{key});
            END IF;"""
            if table == "lineages":
                fields = ("lineage_id", "revision", "title", "project_id", "leader_resident_id",
                          "is_project_entry", "lineage_membership")
                if kind == "home_scheduled":
                    fields = ("lineage_id", "revision", "runtime_revision")
                changed = " OR ".join(f"OLD.{c} IS DISTINCT FROM NEW.{c}" for c in fields)
                hint = f"IF TG_OP <> 'UPDATE' OR {changed} THEN {hint} END IF;"
            hints.append(hint)
        predicate = ""
        if table == "conversation_input_states":
            predicate = "IF OLD.state IS DISTINCT FROM 'failed' AND NEW.state IS DISTINCT FROM 'failed' THEN RETURN NULL; END IF;"
        elif table == "resident_creation_operations":
            predicate = """IF NOT (coalesce(starts_with(OLD.creation_key,'personal-phone-assistant:'),false)
                OR coalesce(starts_with(NEW.creation_key,'personal-phone-assistant:'),false)) THEN RETURN NULL; END IF;"""
        body = f"""DECLARE home text;
            BEGIN

              {' '.join(hints)}
              IF TG_OP='UPDATE' AND NOT ({differences(projected)}) THEN RETURN NULL; END IF;
              {predicate}
              FOR home IN SELECT DISTINCT lineage_id FROM ({_homes(table, cols)}) h
                          WHERE lineage_id IS NOT NULL ORDER BY lineage_id LOOP
                INSERT INTO lineage_snapshot_versions AS v
                  SELECT l.lineage_id,'{domain}',mod(pg_backend_pid(),64),pg_current_xact_id()::text::bigint
                  FROM lineages l WHERE l.lineage_id=home FOR KEY SHARE
                ON CONFLICT(lineage_id,domain,bucket) DO UPDATE SET version=excluded.version
                  WHERE v.version<>excluded.version;
                IF FOUND THEN PERFORM state_notify(TG_TABLE_SCHEMA,'snapshot',home); END IF;
              END LOOP;
              RETURN NULL;
            END"""
        trigger = "snapshot_" + table
        qualified = sql.Identifier(schema, table)
        function = sql.Identifier(schema, trigger)
        connection.execute(sql.SQL("CREATE OR REPLACE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql "
                                   "SET search_path TO {} AS {}").format(
                                       function, sql.Identifier(schema), sql.Literal(body)))
        connection.execute(sql.SQL("CREATE OR REPLACE TRIGGER {} AFTER INSERT OR DELETE ON {} "
                                   "FOR EACH ROW EXECUTE FUNCTION {}()").format(
                                       sql.Identifier(trigger), qualified, function))
        connection.execute(sql.SQL("CREATE OR REPLACE TRIGGER {} AFTER UPDATE ON {} "
                                   "FOR EACH ROW WHEN ({}) EXECUTE FUNCTION {}()").format(
            sql.Identifier(trigger + "_update"), qualified, sql.SQL(differences(observed)), function))
