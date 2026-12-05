"""Workspace identity dependencies of unpublished Society operations."""
from management_common.database.identifiers import quote_identifier
from pathlib import Path

from management_portal.resources import get_resource_service
from management_portal.resources.errors import RESELECT_WORKSPACE, WorkspaceRetired
from management_portal.resources.workspace.dependencies import matches_creation, require_active_workspaces
from management_common.portal.database import _database_schema
from management_portal.resources.workspace.store import get_workspace_store

from ..identity.resource_ids import validate_id


_RESOURCE_UNKNOWN_REASONS = frozenset({
    "schema_unavailable",
    "missing_declaration", "invalid_declaration",
})


_BINDING_FENCE = "workspace_binding_active"
_BINDING_TABLES = ("residents", "resident_workspace_bindings")


def _binding_fence_installed(connection, schema):
    return connection.execute(
        "SELECT count(*)=2 AS installed FROM pg_catalog.pg_trigger t "
        "JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
        "JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid "
        "WHERE n.nspname=%s AND c.relname=ANY(%s) AND t.tgname=%s "
        "AND p.pronamespace=n.oid AND p.proname=%s AND t.tgenabled IN ('O','A') "
        "AND t.tgtype=21 AND NOT t.tgisinternal AND t.tgqual IS NULL "
        "AND t.tgnargs=0 AND t.tgattr=''::int2vector",
        (schema, list(_BINDING_TABLES), _BINDING_FENCE, _BINDING_FENCE),
    ).fetchone()["installed"]


def workspace_binding_fence_installed(*, connection):
    """Pin both binding tables against trigger DDL until retirement commits."""
    from psycopg.errors import InsufficientPrivilege, LockNotAvailable, UndefinedTable

    if not connection.in_transaction:
        raise RuntimeError("Workspace retirement requires the original write transaction")
    schema = _database_schema("society")
    tables = ", ".join(f'"{schema}".{table}' for table in _BINDING_TABLES)
    try:
        with connection.raw.transaction():  # savepoint, keep the caller TX usable on contention
            connection.execute(f"LOCK TABLE {tables} IN ROW EXCLUSIVE MODE NOWAIT")
    except (InsufficientPrivilege, LockNotAvailable, UndefinedTable):
        return False
    return _binding_fence_installed(connection, schema)


def install_workspace_binding_fence(connection):
    schema = connection.execute("SELECT current_schema() AS schema_name").fetchone()["schema_name"]
    if _binding_fence_installed(connection, schema):
        return
    lineage = quote_identifier(schema)
    workspace = f'"{_database_schema("workspace")}".workspaces'
    cleanup = f'"{_database_schema("directory_lifecycle")}".cleanup:paths'
    registry = f'"{_database_schema("resource_registry")}".deleted_identities'
    # AFTER sees the actual INSERT/UPDATE result of an UPSERT. An unrelated
    # save of an existing historical owned reference doesn't create a binding.
    connection.execute(f"""CREATE OR REPLACE FUNCTION {lineage}.{_BINDING_FENCE}()
        RETURNS trigger LANGUAGE plpgsql AS $body$
        DECLARE target text;
        BEGIN
            IF TG_TABLE_NAME='residents' THEN
                IF TG_OP='UPDATE' AND OLD.owned_workspace_id IS NOT DISTINCT FROM NEW.owned_workspace_id THEN
                    RETURN NULL;
                END IF;
                target := NEW.owned_workspace_id;
            ELSE
                target := NEW.workspace_id;
            END IF;
            -- An old writer may already hold a Resident row lock. Never wait
            -- for retirement in that order. New writers take this lock first.
            IF NOT pg_try_advisory_xact_lock(hashtextextended('{cleanup}',0)) THEN
                RAISE EXCEPTION 'Concurrent Workspace binding decision' USING ERRCODE='40001';
            END IF;
            PERFORM 1 FROM {workspace} WHERE workspace_id=target FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION '{RESELECT_WORKSPACE}' USING ERRCODE='23514';
            END IF;
            IF EXISTS (SELECT 1 FROM {registry} WHERE kind='workspace' AND resource_id=target) THEN
                RAISE EXCEPTION '{RESELECT_WORKSPACE}' USING ERRCODE='23514';
            END IF;
            RETURN NULL;
        END $body$""")
    # Existing owners may lack an unrelated binding table. Fence every table
    # that exists; a missing sibling must not remove protection from this one.
    # Retirement still requires both tables and both installed triggers.
    for table in _BINDING_TABLES:
        if connection.execute("SELECT to_regclass(%s) AS rel", (f"{lineage}.{table}",)).fetchone()["rel"] is None:
            continue
        connection.execute(f"CREATE OR REPLACE TRIGGER {_BINDING_FENCE} AFTER INSERT OR UPDATE "
                           f"ON {lineage}.{table} FOR EACH ROW EXECUTE FUNCTION {lineage}.{_BINDING_FENCE}()")
        connection.execute(f"ALTER TABLE {lineage}.{table} ENABLE TRIGGER {_BINDING_FENCE}")


# A scope is enlisted by the directory journal and survives every filesystem
# and dependency phase. Locations change during commit; Workspace IDs do not.
_MOVE_FENCE = "workspace_binding_move"


def _move_trigger_body(lineage):
    cleanup = f'"{_database_schema("directory_lifecycle")}".cleanup:paths'
    workspace = f'"{_database_schema("workspace")}".workspaces'
    return f"""
    DECLARE before_id text; after_id text; affected_id text;
    BEGIN
        IF TG_TABLE_NAME = 'residents' THEN
            IF TG_OP = 'UPDATE' AND OLD.resident_id = NEW.resident_id
               AND OLD.owned_workspace_id IS NOT DISTINCT FROM NEW.owned_workspace_id THEN
                RETURN NULL;
            END IF;
            IF TG_OP <> 'INSERT' THEN before_id := OLD.owned_workspace_id; END IF;
            IF TG_OP <> 'DELETE' THEN after_id := NEW.owned_workspace_id; END IF;
        ELSE
            IF TG_OP = 'UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN RETURN NULL; END IF;
            IF TG_OP <> 'INSERT' THEN before_id := OLD.workspace_id; END IF;
            IF TG_OP <> 'DELETE' THEN after_id := NEW.workspace_id; END IF;
        END IF;
        IF before_id IS NULL AND after_id IS NULL THEN RETURN NULL; END IF;
        IF NOT pg_try_advisory_xact_lock(hashtextextended('{cleanup}', 0)) THEN
            RAISE EXCEPTION 'Concurrent Workspace move decision' USING ERRCODE='40001';
        END IF;
        -- The transaction lock orders writers but cannot advance a fixed snapshot.
        IF current_setting('transaction_isolation') IN ('repeatable read', 'serializable') THEN
            FOR affected_id IN SELECT DISTINCT id FROM unnest(ARRAY[before_id, after_id]) AS changes(id)
                               WHERE id IS NOT NULL ORDER BY id LOOP
                PERFORM 1 FROM {workspace} WHERE workspace_id=affected_id FOR SHARE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Workspace move witness is absent in this snapshot' USING ERRCODE='40001';
                END IF;
            END LOOP;
        END IF;
        IF EXISTS (SELECT 1 FROM {lineage}.workspace_move_scopes
                   WHERE workspace_ids && ARRAY[before_id, after_id]) THEN
            RAISE EXCEPTION 'Workspace binding reserved for directory move' USING ERRCODE='23514';
        END IF;
        RETURN NULL;
    END
    """


def _move_triggers_installed(connection, schema, body):
    return connection.execute("""
        SELECT count(*)=2 AS installed FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_language l ON l.oid=p.prolang
        WHERE n.nspname=%s AND c.relname=ANY(%s) AND t.tgname=%s
          AND p.pronamespace=n.oid AND p.proname=t.tgname AND p.prosrc=%s
          AND l.lanname='plpgsql' AND p.provolatile='v' AND t.tgenabled='A'
          AND t.tgtype=29 AND NOT t.tgisinternal AND t.tgqual IS NULL
          AND NOT t.tgdeferrable AND t.tgnargs=0 AND t.tgattr=''::int2vector
    """, (schema, list(_BINDING_TABLES), _MOVE_FENCE, body)).fetchone()["installed"]


def install_workspace_move_fence(connection):
    schema = connection.execute("SELECT current_schema() AS schema_name").fetchone()["schema_name"]
    lineage = quote_identifier(schema)
    body = _move_trigger_body(lineage)
    if (connection.execute("SELECT to_regclass(%s) AS relation", (f"{lineage}.workspace_move_scopes",)).fetchone()["relation"]
            and _move_triggers_installed(connection, schema, body)):
        return
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {lineage}.workspace_move_scopes(
        operation_id text PRIMARY KEY, workspace_ids text[] NOT NULL CHECK(cardinality(workspace_ids)>0),
        relations jsonb NOT NULL)""")
    connection.execute(f"CREATE OR REPLACE FUNCTION {lineage}.{_MOVE_FENCE}() "
                       f"RETURNS trigger LANGUAGE plpgsql AS $body${body}$body$")
    for table in _BINDING_TABLES:
        if connection.execute("SELECT to_regclass(%s) AS rel", (f"{lineage}.{table}",)).fetchone()["rel"] is None:
            continue
        connection.execute(f"CREATE OR REPLACE TRIGGER {_MOVE_FENCE} AFTER INSERT OR UPDATE OR DELETE "
                           f"ON {lineage}.{table} FOR EACH ROW EXECUTE FUNCTION {lineage}.{_MOVE_FENCE}()")
        connection.execute(f"ALTER TABLE {lineage}.{table} ENABLE ALWAYS TRIGGER {_MOVE_FENCE}")


def _lock_move_scope(connection):
    from management_common.directory.cleanup_store import DirectoryCleanupStore

    if not connection.in_transaction or connection.execute("SHOW transaction_isolation").fetchone()[0] != "read committed":
        raise RuntimeError("Workspace move requires the journal's read committed transaction")
    DirectoryCleanupStore().lock(connection)
    schema = _database_schema("society")
    lineage = f'"{schema}"'
    # This pins both binding tables against trigger DDL in this decision TX.
    if not (workspace_binding_fence_installed(connection=connection)
            and _move_triggers_installed(connection, schema, _move_trigger_body(lineage))):
        raise ValueError("Workspace binding move fence v3 is unavailable")
    # Unlogged storage could lose the ID scope while the durable journal survives.
    if not connection.execute("SELECT 1 FROM pg_class WHERE oid=to_regclass(%s) "
                              "AND relkind='r' AND relpersistence='p'",
                              (f"{lineage}.workspace_move_scopes",)).fetchone():
        raise ValueError("Durable Workspace move scope storage is unavailable")
    return lineage


def _move_relations(connection, lineage, ids):
    rows = connection.execute(f"""
        SELECT 'owned', owned_workspace_id, resident_id, 'true' FROM {lineage}.residents
        WHERE owned_workspace_id=ANY(%s)
        UNION ALL
        SELECT 'binding', workspace_id, resident_id, purpose FROM {lineage}.resident_workspace_bindings
        WHERE workspace_id=ANY(%s)
        ORDER BY 1,2,3,4
    """, (ids, ids)).fetchall()
    return [list(row) for row in rows]


def prepare_workspace_move_scope(operation_id, workspace_ids, *, connection):
    """Enlist the authoritative affected ID set in the same transaction as source reservation."""
    import json

    lineage = _lock_move_scope(connection)
    ids = sorted(set(workspace_ids))
    if not operation_id or not ids:
        raise ValueError("Workspace move requires an operation and affected Workspace IDs")
    for wid in ids:
        validate_id(wid, "workspace")
    table = f"{lineage}.workspace_move_scopes"
    if connection.execute(f"SELECT 1 FROM {table} WHERE operation_id=%s", (operation_id,)).fetchone():
        return verify_workspace_move_scope(operation_id, connection=connection, workspace_ids=ids)
    if connection.execute(f"SELECT 1 FROM {table} WHERE workspace_ids && %s::text[]", (ids,)).fetchone():
        raise ValueError("Workspace binding reserved for another directory move")
    get_workspace_store().fence_binding_snapshots(ids, connection=connection)
    relations = _move_relations(connection, lineage, ids)
    connection.execute(f"INSERT INTO {table}(operation_id,workspace_ids,relations) VALUES (%s,%s,%s::jsonb)",
                       (operation_id, ids, json.dumps(relations)))
    return tuple(ids)


def verify_workspace_move_scope(operation_id, *, connection, workspace_ids=None):
    """Compare the original relations and, when supplied, the commit owner's fresh ID set."""
    lineage = _lock_move_scope(connection)
    row = connection.execute(f"SELECT workspace_ids,relations FROM {lineage}.workspace_move_scopes "
                             "WHERE operation_id=%s FOR UPDATE", (operation_id,)).fetchone()
    if row is None:
        raise ValueError("Missing Workspace move scope")
    ids = row["workspace_ids"]
    if workspace_ids is not None and ids != sorted(set(workspace_ids)):
        raise ValueError("Workspace move scope identities changed")
    if row["relations"] != _move_relations(connection, lineage, ids):
        raise ValueError("Workspace move binding evidence changed")
    return tuple(ids)


def finish_workspace_move_scope(operation_id, *, connection, read_journal):
    """Called after the owner confirms completion or a restored abort within this transaction."""
    lineage = _lock_move_scope(connection)
    row = read_journal(operation_id, connection=connection)
    if row["operation_id"] != operation_id or row["phase"] not in {"completed", "aborted"} or row["last_error"]:
        raise ValueError("Directory journal has not reached a safe terminal phase")
    connection.execute(f"DELETE FROM {lineage}.workspace_move_scopes WHERE operation_id=%s", (operation_id,))


def lock_workspace_selection(record, *, prior, connection):
    """Preflight existing rows; new owned/default rows materialize in this TX."""
    ids = binding_workspace_ids(record["workspace_bindings"])
    owned = record["owned_workspace_id"]
    if not (prior and prior["owned_workspace_id"] == owned and record["owned_workspace"].get("path") == ""):
        ids.add(owned)
    require_active_workspaces(ids, connection=connection, allow_unregistered=True)


def pending_workspace_dependency(workspace_id, *, connection, diagnostics=None):
    """Classify under the caller's directory lock, with optional safe reason pairs.

    The authorized caller may pass an empty list. Only an unknown result adds
    source and reason fields, with no row data or counts.
    """
    from management_portal.resources.creation import pending_creation_workspace_dependency

    validate_id(workspace_id, "workspace")
    resource_notes = []
    resource_options = {"diagnostics": resource_notes} if diagnostics is not None else {}
    resource = pending_creation_workspace_dependency(workspace_id, connection=connection, **resource_options)
    if resource == "dependent":
        return resource
    resident_reasons, handoff_reasons = set(), set()
    resident = _pending_resident_dependency(workspace_id, connection=connection, unknown_reasons=resident_reasons)
    handoff = _pending_handoff_dependency(workspace_id, connection=connection, unknown_reasons=handoff_reasons)
    if "dependent" in (resident, handoff):
        return "dependent"
    if "unknown" not in (resource, resident, handoff):
        return "independent"
    if diagnostics is not None:
        resource_reasons = {
            reason for note in resource_notes
            if isinstance(note, dict)
            and isinstance(reason := note.get("reason"), str)
            and reason in _RESOURCE_UNKNOWN_REASONS
        }
        for source, status, reasons in (
            ("resource_creation", resource, resource_reasons),
            ("resident_creation_intent", resident, resident_reasons),
            ("workspace_handoff", handoff, handoff_reasons),
        ):
            if status == "unknown":
                diagnostics.extend(
                    {"source": source, "reason": reason}
                    for reason in sorted(reasons or {"evidence_unavailable"})
                )
    return "unknown"


def _pending_resident_dependency(workspace_id, *, connection, unknown_reasons):
    from management_portal.resources.creation import (
        CreationDependencyUnknown, creation_dependency_record, creation_operation_key,
    )
    from .creation_intents import pending_resident_workspace_intents

    for row in pending_resident_workspace_intents(connection):
        record = row["record"]
        if not isinstance(record, dict) or any(
            not isinstance(record.get(field), str) or not record[field] for field in ("resident_id", "created_by")
        ):
            unknown_reasons.add("intent_snapshot_incomplete")
            continue
        actor, resource_id = record["created_by"], record["resident_id"]
        key = creation_operation_key(actor, row["operation_id"])
        try:
            creation = creation_dependency_record(key, connection=connection)
            if creation:
                if not matches_creation(creation, key=key, resource_id=resource_id, actor=actor,
                                         scope_id=row["scope_id"], payload=row["request"]):
                    unknown_reasons.add("creation_association_mismatch")
                # The Resource reader owns declarations once a creation exists,
                # including the unknown status of any matching legacy NULL row.
                continue
        except CreationDependencyUnknown:
            unknown_reasons.add("creation_association_unavailable")
            continue
        try:
            ids = binding_workspace_ids(record["workspace_bindings"])
            for identity in ids:
                validate_id(identity, "workspace")
            depends = workspace_id in ids or (
                row["operation_id"].startswith("resident:")
                and _possible_default_workspace(workspace_id, record, connection=connection)
            )
        except (KeyError, TypeError, ValueError):
            unknown_reasons.add("workspace_binding_evidence_invalid")
            continue
        if depends:
            return "dependent"
    return "unknown" if unknown_reasons else "independent"


def _possible_default_workspace(workspace_id, record, *, connection):
    from management_common.directory.paths import cleanup_path
    from management_portal.resources.workspace.store import canonical_path, stored_location

    row = get_workspace_store().live_owner_location(workspace_id, connection=connection)
    if not row or row["owner_id"] == workspace_id:
        return False
    if (row["owner_id"] == record.get("lineage_id") and record.get("workspace_path")
            and row["path"] == stored_location(canonical_path(Path(record["workspace_path"]) / "workspace"))):
        return True
    # Leadership is chosen in the graph commit. Until then the Project's
    # owned default at a workspace path is a possible dependency.
    return row["owner_id"] == record.get("project_id") and cleanup_path(row["path"]).name == "workspace"


def _pending_handoff_dependency(workspace_id, *, connection, unknown_reasons):
    schema = _database_schema("society")
    work = f'"{schema}".workspace_handoff_work'
    items = f'"{schema}".lineage_handoff_items'
    edges = f'"{schema}".lineage_edges'
    tables = connection.execute(
        "SELECT to_regclass(%s), to_regclass(%s), to_regclass(%s)", (work, edges, items),
    ).fetchone()
    if tables[0] is None:
        return "independent"
    if tables[1] is None or tables[2] is None:
        unknown_reasons.add("handoff_store_incomplete")
        return "unknown"
    rows = connection.execute(
        f"SELECT i.source_workspace_id,i.target_workspace_id FROM {work} w "
        f"JOIN {edges} e ON e.edge_id=w.edge_id AND e.lineage_id=w.lineage_id "
        f"LEFT JOIN {items} i ON i.edge_id=w.edge_id "
        "WHERE w.kind='handoff' AND w.progress_json->>'status'='preparing' "
        "AND e.edge_type='handoff'",
    )
    for row in rows:
        sources = (row["source_workspace_id"], row["target_workspace_id"])
        if workspace_id in sources:
            return "dependent"
        try:
            validate_id(row["source_workspace_id"], "workspace")
        except (ValueError, TypeError):
            unknown_reasons.add("handoff_source_invalid")
    return "unknown" if unknown_reasons else "independent"


def resident_creation(resource_id, *, actor, intent, bindings):
    from management_portal.resources.creation import Creation

    ids = binding_workspace_ids(bindings)
    get_resource_service().active_workspace_dependencies(sorted(ids))
    return Creation(resource_id, actor=actor, operation_id=intent.key, payload=intent.request,
                    workspace_dependencies=ids)


def binding_workspace_ids(bindings):
    return {binding["workspace_id"] for binding in bindings}


def validate_creation_bindings(creation, bindings, *, connection):
    actual = binding_workspace_ids(bindings)
    creation.assert_workspace_dependencies(actual, connection=connection)
    require_active_workspaces(actual, connection=connection)
