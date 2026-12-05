"""Archive source control states and make copied history non-consumable."""
from management_common.clock import utc_now
from copy import deepcopy

PROGRAM_WORK = ("society", "lineage_program_work")



def cleared_tables():
    from management_common.state.registry import declarations
    return {tuple(table.name.split(".")) for owner in declarations()
            for table in owner.tables if table.name.startswith("society.") and table.export == "clear" and table.purpose == "runtime"}


def verify_frozen(connection):
    """Read-only verification of the exporter's freeze contract in a target DB."""
    from psycopg import sql
    tables = set(connection.execute(
        "SELECT table_schema,table_name FROM information_schema.tables "
        "WHERE table_type='BASE TABLE' AND table_schema NOT IN ('pg_catalog','information_schema')"
    ).fetchall())
    clear = cleared_tables()
    # Owner schema installation materializes local readiness and snapshot counters.
    clear -= {("society", "lineage_snapshot_versions")}
    violations = {}
    for schema, name in sorted(tables):
        predicate = None
        if (schema, name) in clear or (schema, name) == ("society", "resident_sessions"):
            predicate = "TRUE"
        elif name == "conversation_input_states":
            predicate = "state IN ('queued','running')"
        elif (schema, name) == ("society", "conversation_states"):
            predicate = ("state_json IS DISTINCT FROM "
                         """'{"working":false,"active_message_id":"","queue":{"items":[]}}'::jsonb """
                         "OR activity_json IS DISTINCT FROM '[]'::jsonb")
        elif (schema, name) == PROGRAM_WORK:
            predicate = "collection <> 'event_sources' OR payload IS DISTINCT FROM '{\"paused\":true}'::jsonb"
        elif schema == "agent" and name == "executions":
            predicate = "status IN ('preparing','queued','running')"
        elif name in {"trigger_paths", "trigger_path_steps"}:
            predicate = "status IN ('active','pending','running','waiting')"
        if predicate:
            query = sql.SQL("SELECT count(*) FROM {} WHERE {}").format(
                sql.Identifier(schema, name), sql.SQL(predicate))
            violations[schema + "." + name] = connection.execute(query).fetchone()[0]
    if ("society", "lineage_nodes") in tables:
        # Missing progress rows would allow an event source to start by default.
        violations["unpaused_event_sources"] = connection.execute(
            "SELECT count(*) FROM society.lineage_nodes n "
            "LEFT JOIN society.lineage_program_work p ON p.lineage_id=n.lineage_id AND p.key=n.node_id "
            "AND p.collection='event_sources' AND p.secondary='' "
            "WHERE n.node_type='event_source' "
            "AND p.payload->'paused' IS DISTINCT FROM 'true'::jsonb"
        ).fetchone()[0]
    if not violations:
        raise ValueError("No exported control tables found; cannot verify history freeze")
    return {"passed": not any(violations.values()), "violations": violations}


def freeze(tables):
    clear = cleared_tables()
    tables = deepcopy(tables)
    archive = []
    counts = {}
    frozen_at = utc_now()
    path_work = {row["trigger_path_id"]: row["checkpoint_json"]
                 for row in tables.get(("society", "trigger_path_work"), [])}
    for (schema, name), rows in tables.items():
        if (schema, name) in clear:
            for row in rows:
                archive.append({"source_schema": schema, "source_table": name, "row": row})
            counts[schema + "." + name] = len(rows)
            rows.clear()
        elif name == "conversation_input_states":
            for row in rows:
                if row.get("state") in {"queued", "running"}:
                    archive.append({"source_schema": schema, "source_table": name, "row": deepcopy(row)})
                    row["state"] = "cancelled"
                    row["error_json"] = {"code": "distribution.history_frozen", "message": "Source input retained as history; never replayed on installation"}
        elif (schema, name) == ("society", "conversation_states"):
            for row in rows:
                archive.append({"source_schema": schema, "source_table": name, "row": deepcopy(row)})
                row["state_json"] = {"working": False, "active_message_id": "", "queue": {"items": []}}
                row["activity_json"] = []
        elif (schema, name) == PROGRAM_WORK:
            kept = [{**row, "payload": {"paused": True}} for row in rows
                    if row["collection"] == "event_sources" and row["secondary"] == ""]
            counts[".".join(PROGRAM_WORK)] = len(rows) - len(kept)
            rows[:] = kept
        elif schema == "agent" and name == "executions":
            for row in rows:
                if row.get("status") in {"preparing", "queued", "running"}:
                    archive.append({"source_schema": schema, "source_table": name, "row": deepcopy(row)})
                    row["status"] = "cancelled"
        elif name in {'trigger_paths', 'trigger_path_steps'}:
            for row in rows:
                if row.get('status') in {'active', 'pending', 'running', 'waiting'}:
                    archive.append({'source_schema': schema, 'source_table': name, 'row': deepcopy(row)})
                    row['status'] = 'cancelled'
                    row['finished_at'] = frozen_at
                    if name == 'trigger_paths' and row.get('trigger_path_id') in path_work:
                        work = path_work[row['trigger_path_id']]
                        row['revision'] = work['revision'] + 1
                        row['result_json'] = deepcopy(work['result'])
    # Every event source is paused, even when source progress had no row.
    progress = tables.setdefault(PROGRAM_WORK, [])
    existing = {(row["lineage_id"], row["key"]) for row in progress}
    for node in tables.get(("society", "lineage_nodes"), []):
        if node["node_type"] == "event_source" and (node["lineage_id"], node["node_id"]) not in existing:
            progress.append({"lineage_id": node["lineage_id"], "collection": "event_sources",
                             "key": node["node_id"], "secondary": "", "position": 0, "payload": {"paused": True}})
    return tables, archive, {"cleared_control_tables": counts, "archived_control_rows": len(archive), "event_sources_paused": True, "pending_inputs_cancelled": True, "active_trigger_paths_cancelled": True}
