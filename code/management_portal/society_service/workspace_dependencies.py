"""Workspace identity dependencies of unpublished Society operations."""
from pathlib import Path

from management_common.operation_errors import OperationError
from management_common.portal_database import _database_schema
from management_common.resource_lifecycle import current_lifecycle
from management_portal.resources.workspace_store import get_workspace_store

from .identity_contract import validate_id


_RESOURCE_UNKNOWN_REASONS = frozenset({
    "schema_unavailable", "terminal_state_unavailable", "legacy_schema_missing_declaration",
    "missing_declaration", "invalid_declaration",
})


# Versioned trigger/function names are the deployment receipt. Old clients
# can retain connections across an upgrade and publish raw v1 writes.
_BINDING_FENCE = "workspace_binding_active_v2"
_BINDING_TABLES = ("residents", "resident_workspace_bindings")
_RESELECT = "workspace_retired: reselect_workspace (Workspace is no longer active)"


class WorkspaceRetired(OperationError, ValueError):
    def __init__(self):
        super().__init__(_RESELECT, code="workspace_retired", http_status=409,
                         commit_state="not_committed", details={"action": "reselect_workspace"})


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
    schema = _database_schema("lineage")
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
    lineage = '"' + schema.replace('"', '""') + '"'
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
                IF NEW.deleted_at IS NOT NULL OR
                   (TG_OP='UPDATE' AND OLD.deleted_at IS NULL AND
                    OLD.owned_workspace_id IS NOT DISTINCT FROM NEW.owned_workspace_id) THEN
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
            PERFORM 1 FROM {workspace} WHERE workspace_id=target AND deleted_at IS NULL FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION '{_RESELECT}' USING ERRCODE='23514';
            END IF;
            IF to_regclass('{registry}') IS NOT NULL THEN
                IF EXISTS (SELECT 1 FROM {registry} WHERE resource_id=target) THEN
                    RAISE EXCEPTION '{_RESELECT}' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NULL;
        END $body$""")
    # Existing owners may lack an unrelated binding table. Fence every table
    # that exists; a missing sibling must not remove protection from this one.
    # Retirement still requires both tables and both installed triggers.
    for table in _BINDING_TABLES:
        if connection.execute("SELECT to_regclass(%s)", (f"{lineage}.{table}",)).fetchone()[0] is None:
            continue
        connection.execute(f"CREATE OR REPLACE TRIGGER {_BINDING_FENCE} AFTER INSERT OR UPDATE "
                           f"ON {lineage}.{table} FOR EACH ROW EXECUTE FUNCTION {lineage}.{_BINDING_FENCE}()")
        connection.execute(f"ALTER TABLE {lineage}.{table} ENABLE TRIGGER {_BINDING_FENCE}")


# A scope is enlisted by the directory journal and survives every filesystem
# and dependency phase. Locations change during commit; Workspace IDs do not.
_MOVE_FENCE = "workspace_binding_move_v3"
_MOVE_EPOCH = "workspace_binding_move_v3_epoch"


def _move_trigger_body(lineage):
    cleanup = f'"{_database_schema("directory_lifecycle")}".cleanup:paths'
    return f"""
    DECLARE before_id text; after_id text;
    BEGIN
        IF TG_TABLE_NAME = 'residents' THEN
            IF TG_OP = 'UPDATE' AND OLD.resident_id = NEW.resident_id
               AND OLD.owned_workspace_id IS NOT DISTINCT FROM NEW.owned_workspace_id
               AND (OLD.deleted_at IS NULL) = (NEW.deleted_at IS NULL) THEN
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
        -- Fixed-snapshot writers must see a scope published after their snapshot
        -- or abort. Locking a changed epoch row raises a serialization failure.
        IF current_setting('transaction_isolation') IN ('repeatable read', 'serializable') THEN
            PERFORM 1 FROM {lineage}.lineage_meta WHERE key='{_MOVE_EPOCH}' FOR SHARE;
            IF NOT FOUND THEN RAISE EXCEPTION 'Missing Workspace move epoch' USING ERRCODE='40001'; END IF;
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
    lineage = '"' + schema.replace('"', '""') + '"'
    body = _move_trigger_body(lineage)
    has_meta = connection.execute("SELECT to_regclass(%s)", (f"{lineage}.lineage_meta",)).fetchone()[0] is not None
    if (connection.execute("SELECT to_regclass(%s) AS relation", (f"{lineage}.workspace_move_scopes",)).fetchone()["relation"]
            and _move_triggers_installed(connection, schema, body)
            and (not has_meta or connection.execute(
                f"SELECT 1 FROM {lineage}.lineage_meta WHERE key=%s", (_MOVE_EPOCH,)).fetchone())):
        return
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {lineage}.workspace_move_scopes(
        operation_id text PRIMARY KEY, workspace_ids text[] NOT NULL CHECK(cardinality(workspace_ids)>0),
        relations jsonb NOT NULL)""")
    # Do not recreate missing metadata for unrelated readers. Preparing a move
    # and fixed-snapshot binding writes still require the real epoch below;
    # existing read-committed writers remain fenced by persisted move scopes.
    if has_meta:
        connection.execute(f"INSERT INTO {lineage}.lineage_meta(key,value) VALUES (%s,'0') ON CONFLICT DO NOTHING",
                           (_MOVE_EPOCH,))
    connection.execute(f"CREATE OR REPLACE FUNCTION {lineage}.{_MOVE_FENCE}() "
                       f"RETURNS trigger LANGUAGE plpgsql AS $body${body}$body$")
    for table in _BINDING_TABLES:
        if connection.execute("SELECT to_regclass(%s)", (f"{lineage}.{table}",)).fetchone()[0] is None:
            continue
        connection.execute(f"CREATE OR REPLACE TRIGGER {_MOVE_FENCE} AFTER INSERT OR UPDATE OR DELETE "
                           f"ON {lineage}.{table} FOR EACH ROW EXECUTE FUNCTION {lineage}.{_MOVE_FENCE}()")
        connection.execute(f"ALTER TABLE {lineage}.{table} ENABLE ALWAYS TRIGGER {_MOVE_FENCE}")


def _lock_move_scope(connection):
    from management_common.directory_cleanup_store import DirectoryCleanupStore

    if not connection.in_transaction or connection.execute("SHOW transaction_isolation").fetchone()[0] != "read committed":
        raise RuntimeError("Workspace move requires the journal's read committed transaction")
    DirectoryCleanupStore(create=False).lock(connection)
    schema = _database_schema("lineage")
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
    if not connection.execute(f"SELECT 1 FROM {lineage}.lineage_meta WHERE key=%s FOR SHARE",
                              (_MOVE_EPOCH,)).fetchone():
        raise ValueError("Workspace binding move epoch is unavailable")
    return lineage


def _move_relations(connection, lineage, ids):
    rows = connection.execute(f"""
        SELECT 'owned', owned_workspace_id, resident_id, (deleted_at IS NULL)::text FROM {lineage}.residents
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
    relations = _move_relations(connection, lineage, ids)
    connection.execute(f"INSERT INTO {table}(operation_id,workspace_ids,relations) VALUES (%s,%s,%s::jsonb)",
                       (operation_id, ids, json.dumps(relations)))
    # A new tuple version is sufficient for old fixed snapshots, even with unchanged value.
    connection.execute(f"UPDATE {lineage}.lineage_meta SET value=value WHERE key=%s", (_MOVE_EPOCH,))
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
    if not (prior and prior["owned_workspace_id"] == owned and record["owned_workspace"].get("status") == "deleted"):
        ids.add(owned)
    store = get_workspace_store()
    rows = connection.execute(f"SELECT deleted_at FROM {store.table} WHERE workspace_id=ANY(%s) "
                              "ORDER BY workspace_id FOR SHARE", (sorted(ids),))
    if any(row["deleted_at"] is not None for row in rows):
        raise WorkspaceRetired()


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


def _matches_creation(row, *, key, resource_id, actor, scope_id, payload):
    return row and (
        row["operation_id"], row["resource_id"], row["actor"], row["scope_id"], row["payload"]
    ) == (key, resource_id, actor, scope_id, payload)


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
                if not _matches_creation(creation, key=key, resource_id=resource_id, actor=actor,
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
    from management_common.directory_paths import cleanup_path
    from management_portal.resources.workspace_store import canonical_path, stored_location

    table = f'"{_database_schema("workspace")}".workspaces'
    row = connection.execute(
        f"SELECT owner_id,path FROM {table} WHERE workspace_id=%s AND deleted_at IS NULL",
        (workspace_id,),
    ).fetchone()
    if not row or row["owner_id"] == workspace_id:
        return False
    if (row["owner_id"] == record.get("lineage_id") and record.get("workspace_path")
            and row["path"] == stored_location(canonical_path(Path(record["workspace_path"]) / "workspace"))):
        return True
    # Leadership is chosen in the graph commit. Until then the Project's
    # owned default at a workspace path is a possible dependency.
    return row["owner_id"] == record.get("project_id") and cleanup_path(row["path"]).name == "workspace"


def _pending_handoff_dependency(workspace_id, *, connection, unknown_reasons):
    schema = _database_schema("lineage")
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
        "WHERE w.progress_json::jsonb->>'status'='preparing' "
        "AND e.edge_type='handoff' AND e.deleted_at IS NULL",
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


def recoverable_workspace_dependencies(resource_id, *, actor, operation_id, payload, workspace_ids):
    """A uniquely matched unfinished old allocation may finish under its original NULL."""
    from management_portal.resources.creation import (
        CreationDependencyUnknown, creation_dependency_record, creation_operation_key,
    )

    ids = tuple(sorted(set(workspace_ids)))
    key = creation_operation_key(actor, operation_id)
    workspaces = get_workspace_store()
    with workspaces.database.transaction() as connection:
        workspaces.cleanup.lock(connection)
        require_active_workspaces(ids, connection=connection)
        try:
            row = creation_dependency_record(key, connection=connection)
        except CreationDependencyUnknown:
            # The typed prepare path owns schema creation and rejects any old
            # NULL or conflicting row. Never choose legacy from missing proof.
            return ids
        if (row and not row["completed"] and not row["aborted"]
                and row["workspace_dependencies"] is None
                and _matches_creation(row, key=key, resource_id=resource_id, actor=actor,
                                      scope_id=current_lifecycle(), payload=payload)):
            return None
    return ids


def resident_creation(resource_id, *, actor, intent, bindings):
    from management_portal.resources.creation import Creation

    ids = binding_workspace_ids(bindings)
    creation = Creation(resource_id, actor=actor, operation_id=intent.key, payload=intent.request,
                        workspace_dependencies=ids)
    # Construction enlists the Resource schema upgrade before reading old rows.
    # The Resource writer still compares the original declaration under its lease.
    if recoverable_workspace_dependencies(
        resource_id, actor=actor, operation_id=intent.key, payload=intent.request, workspace_ids=ids,
    ) is None:
        creation.workspace_dependencies = None
    return creation


def binding_workspace_ids(bindings):
    return {binding["workspace_id"] for binding in bindings}


def require_active_workspaces(workspace_ids, *, connection):
    """Take the retirement lock before checking the rows a binding can publish."""
    identities = sorted(set(workspace_ids))
    if not identities:
        return
    if not connection.in_transaction:
        raise RuntimeError("Workspace dependency validation requires the owner transaction")
    workspaces = get_workspace_store()
    workspaces.cleanup.lock(connection)
    rows = connection.execute(
        f"SELECT workspace_id FROM {workspaces.table} "
        "WHERE workspace_id=ANY(%s) AND deleted_at IS NULL "
        "ORDER BY workspace_id FOR SHARE",
        (identities,),
    ).fetchall()
    if len(rows) != len(identities):
        raise WorkspaceRetired()


def validate_creation_bindings(creation, bindings, *, connection, legacy=False):
    actual = binding_workspace_ids(bindings)
    if legacy:
        from management_portal.resources.creation import CreationDependencyUnknown, creation_dependency_record

        get_workspace_store().cleanup.lock(connection)
        row = creation_dependency_record(creation.key, connection=connection)
        if (not _matches_creation(row, key=creation.key, resource_id=creation.resource_id,
                                  actor=creation.actor, scope_id=current_lifecycle(), payload=creation.payload)
                or row["completed"] or row["aborted"] or row["workspace_dependencies"] is not None):
            raise CreationDependencyUnknown("Legacy Workspace dependency proof changed before commit")
    else:
        creation.assert_workspace_dependencies(actual, connection=connection)
    require_active_workspaces(actual, connection=connection)
