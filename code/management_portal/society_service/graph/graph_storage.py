"""One identity/ownership table for graph nodes and one for graph connections.

Executable configuration belongs to its typed owner. Function Block boundaries
and element ownership are relations. The runtime consumes an assembled program,
built by this module in batch reads.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any
from management_common.database.time import decode_times
from management_common.json_columns import json_text

from .. import blackboard_storage
from . import edge_storage
from .edge_storage import WIRE_TYPES
from ..lineage.definition_contract import EDGE_FAMILIES, PROGRAM_SCHEMA
from ..definition_collections import column, declarations, decode, matches_encoded_row, typed_values, upsert_many, validate_fields


# Historical decision components keep their stored kind when the board constraint is widened.
NODE_TYPES = ("resident", "event_source", "effect", "seed", "function_block", "blackboard",
              "loop", "filter", "selector", "reducer")
RELATION_TYPES = ("inheritance", "absorption", "handoff", "candidate_fork")
COMPONENT_FIELDS = {"title": "text", "client_key": "text", "config": "object", "created_by_principal_id": "text"}
CONTROL_FIELDS = {"control_kind":"text", "control_settings":"object"}
EDGE_FIELDS = {
    "label": "text", "client_key": "text", "config": "object",
    "revision_request_id": "text", "explanation": "text", "operation_contract": "object", "note": "text",
}
BLOCK_FIELDS = {"title": "text", "template_id": "text", "created_at": "instant",
                "created_by": "text", "updated_at": "instant", "updated_by": "text", "role": "object"}

COLUMNS = {
    **edge_storage.COLUMNS,
    "lineage_nodes": ("node_id", "lineage_id", "node_type", "control"),
    "lineage_node_references": ("lineage_id", "node_id"),
    "lineage_components": ("node_id", *[column(k, v) for k, v in COMPONENT_FIELDS.items()]),
    "lineage_edges": ("edge_id", "lineage_id", "edge_type", "source_node_id", "source_port", "target_node_id", "target_port", *[column(k, v) for k, v in EDGE_FIELDS.items()], "target_edge_id"),
    "function_blocks": ("function_block_id", "lineage_id", "title", "template_id", "x", "y", "created_at", "created_by", "updated_at", "updated_by", "role_json"),
    "function_block_elements": ("function_block_id", "element_id", "element_kind", "element_key"),
}
RECOVERY_INDEXES = {
    "lineage_event_sources_idx": "ON lineage_nodes(lineage_id,node_id) WHERE node_type='event_source'",
}


def observation_lineage_ids(connection: Any, event_types: set[str]) -> set[str]:
    """Bootstrap enabled observations, including timers not yet assigned a cursor."""
    return {row["lineage_id"] for row in connection.execute("""
        SELECT n.lineage_id FROM lineage_nodes n JOIN lineage_components c USING(node_id)
        LEFT JOIN lineage_program_work p ON p.lineage_id=n.lineage_id AND p.collection='event_sources' AND p.key=n.node_id
        WHERE n.node_type='event_source'
            AND c.config_json->>'event_type'=ANY(%s)
            AND COALESCE(p.payload->>'paused','false')<>'true'
    """, (sorted(event_types),)).fetchall()}


def create_schema(connection: Any) -> None:
    connection.execute(f"""CREATE TABLE lineage_nodes (
        node_id TEXT PRIMARY KEY, lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        node_type TEXT NOT NULL CHECK(node_type IN {NODE_TYPES}),
        control JSONB CHECK(control IS NULL OR (control ? 'control_kind' AND control->>'control_kind' IN ('filter','selector','reducer','loop'))))""")
    connection.execute("CREATE INDEX lineage_nodes_lineage_idx ON lineage_nodes(lineage_id,node_type,node_id)")
    connection.execute("""CREATE TABLE lineage_node_references (
        lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        node_id TEXT NOT NULL REFERENCES lineage_nodes(node_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
        PRIMARY KEY(lineage_id,node_id))""")
    connection.execute(f"CREATE TABLE lineage_components (node_id TEXT PRIMARY KEY REFERENCES lineage_nodes(node_id) "
                       f"ON DELETE CASCADE, {declarations(COMPONENT_FIELDS)})")
    connection.execute(f"""CREATE TABLE lineage_edges (
        edge_id TEXT PRIMARY KEY, lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        edge_type TEXT CHECK(edge_type IN {WIRE_TYPES + RELATION_TYPES}),
        source_node_id TEXT REFERENCES lineage_nodes(node_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
        source_port TEXT, target_node_id TEXT REFERENCES lineage_nodes(node_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
        target_port TEXT, {declarations(EDGE_FIELDS)},
        target_edge_id TEXT REFERENCES lineage_edges(edge_id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT lineage_edges_endpoints_check CHECK(edge_type IS NOT NULL AND source_node_id IS NOT NULL AND (target_node_id IS NOT NULL OR edge_type='watch')),
        CONSTRAINT lineage_edges_binding_ports_check CHECK(edge_type NOT IN ('watch','target') OR
            (target_port IS NULL AND source_port IS NOT NULL AND (edge_type<>'watch' OR source_port='watch'))))""")
    edge_storage.create_schema(connection)
    connection.execute("CREATE INDEX lineage_edges_lineage_idx ON lineage_edges(lineage_id,edge_type,edge_id)")
    connection.execute("CREATE INDEX lineage_edges_source_idx ON lineage_edges(source_node_id)")
    connection.execute("CREATE INDEX lineage_edges_target_idx ON lineage_edges(target_node_id)")
    for name, definition in RECOVERY_INDEXES.items():
        connection.execute(f"CREATE INDEX {name} {definition}")
    create_function_block_schema(connection)


def create_function_block_schema(connection: Any) -> None:
    connection.execute("""CREATE TABLE function_blocks (
        function_block_id TEXT PRIMARY KEY REFERENCES lineage_nodes(node_id) ON DELETE CASCADE,
        lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        title TEXT NOT NULL DEFAULT '', template_id TEXT, x DOUBLE PRECISION, y DOUBLE PRECISION,
        created_at TIMESTAMPTZ NOT NULL, created_by TEXT NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL, updated_by TEXT NOT NULL, role_json JSONB)""")
    connection.execute("""CREATE TABLE function_block_elements (
        function_block_id TEXT NOT NULL REFERENCES function_blocks(function_block_id) ON DELETE CASCADE,
        element_id TEXT NOT NULL,
        element_kind TEXT NOT NULL CHECK(element_kind IN ('resident','component','wire','function_block')),
        element_key TEXT, PRIMARY KEY(function_block_id,element_id))""")
    connection.execute("CREATE UNIQUE INDEX function_block_elements_owner_idx ON function_block_elements(element_id)")


def _reconcile(connection: Any, table: str, owner_column: str, owner: str, key_columns: tuple[str, ...], rows: list[dict[str, Any]]) -> None:
    """Delete only removed relations; preserve stable rows for unchanged members."""
    columns = tuple(rows[0]) if rows else key_columns
    current = {tuple(row[k] for k in key_columns): dict(row) for row in connection.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE {owner_column}=%s", (owner,)).fetchall()}
    desired = {tuple(row[k] for k in key_columns) for row in rows}
    if len(desired) != len(rows):
        raise ValueError(f"Duplicate {table} relation")
    removed = [(owner, *key) for key in current.keys() - desired]
    if removed:
        connection.executemany(f"DELETE FROM {table} WHERE {owner_column}=%s AND " + " AND ".join(f"{k}=%s" for k in key_columns), removed)
    upsert_many(connection, table, (owner_column, *key_columns), [
        {owner_column: owner, **row} for row in rows
        if current.get(tuple(row[k] for k in key_columns)) != row
    ])


def _put_nodes(connection: Any, nodes: list[dict]) -> None:
    if nodes:
        from management_common.directory.dependencies import prepare_write
        prepare_write(connection)
        connection.executemany(
            "INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,%s) "
            "ON CONFLICT(node_id) DO UPDATE SET node_type=excluded.node_type "
            "WHERE lineage_nodes.lineage_id=excluded.lineage_id AND lineage_nodes.node_type<>'resident' "
            "AND lineage_nodes.node_type IS DISTINCT FROM excluded.node_type",
            [(row['node_id'], row['lineage_id'], row['node_type']) for row in nodes])
        if connection.execute("SELECT 1 FROM lineage_nodes WHERE node_id=ANY(%s) "
                              "AND (node_type='resident' OR lineage_id<>%s) LIMIT 1",
                              ([row['node_id'] for row in nodes], nodes[0]['lineage_id'])).fetchone():
            raise ValueError('Graph node already belongs to another owner')


def put(connection: Any, lineage_id: str, value: Mapping[str, Any]) -> None:
    assert_writable_ids(connection, value)
    program = value.get("program") or {}
    validate_fields(program, {"schema", "components", "wires"}, "program")
    components = program.get("components") or []
    blocks = value.get("function_blocks") or []
    resident_ids = [item["id"] for item in value.get("nodes") or []]
    # Registered Residents always retain their graph identity, including after
    # deletion. A Project canvas references that identity without moving it.
    def resident_homes(ids):
        if not ids:
            return {}
        rows = connection.execute("SELECT node_id,lineage_id,node_type FROM lineage_nodes WHERE node_id=ANY(%s) "
                                  "ORDER BY node_id FOR SHARE", (ids,)).fetchall()
        if any(row['node_type'] != 'resident' for row in rows):
            raise ValueError('Resident projection conflicts with an existing graph node')
        return {row['node_id']: row['lineage_id'] for row in rows}

    homes = resident_homes(resident_ids)
    missing = sorted(set(resident_ids) - homes.keys())
    if missing:
        # Two graph publishers may discover the same new identity. Membership
        # belongs to registration; a conflicting insert is a canvas reference.
        from management_common.directory.dependencies import prepare_write
        prepare_write(connection)  # Rolling databases may still have the old trigger.
        connection.executemany("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,'resident') "
                               "ON CONFLICT(node_id) DO NOTHING", [(rid, lineage_id) for rid in missing])
        homes.update(resident_homes(missing))
    controls = []
    for item in value.get("nodes") or []:
        rid = item["id"]
        if homes[rid] != lineage_id:
            continue
        validate_fields(item, {"id", *CONTROL_FIELDS, "title", "resident_title", "backend", "created_at", "updated_at", "x", "y", "role", "workspace", "status", "last_execution"}, "Resident graph projection")
        if item.get("control_kind"):
            controls.append((rid, {k: item[k] for k in CONTROL_FIELDS if k in item}))
    _reconcile(connection, "lineage_node_references", "lineage_id", lineage_id, ("node_id",), [{"node_id": rid} for rid in resident_ids if homes[rid] != lineage_id])
    component_nodes = []
    component_rows = []
    for item in components:
        validate_fields(item, {"id", "kind", "x", "y", *COMPONENT_FIELDS, *CONTROL_FIELDS}, "component")
        if item.get("control_kind"):
            controls.append((item["id"], {k: item[k] for k in CONTROL_FIELDS if k in item}))
        component_nodes.append({"node_id": item["id"], "lineage_id": lineage_id, "node_type": item["kind"]})
        component_rows.append({"node_id": item["id"], **typed_values(item, COMPONENT_FIELDS)})
    _put_nodes(connection, component_nodes)
    upsert_many(connection, "lineage_components", ("node_id",), component_rows)
    connection.execute("UPDATE lineage_nodes SET control=NULL WHERE lineage_id=%s AND control IS NOT NULL "
                       "AND NOT(node_id=ANY(%s))", (lineage_id, [node for node, _ in controls]))
    if controls:
        connection.executemany("UPDATE lineage_nodes SET control=%s WHERE node_id=%s AND control IS DISTINCT FROM %s",
                               [(json_text(control), node, json_text(control)) for node, control in controls])
    desired_owners = {e["id"]: b["id"] for b in blocks for e in b.get("elements") or []}
    removed_members = [(row['function_block_id'], row['element_id']) for row in connection.execute(
        "SELECT e.function_block_id,e.element_id FROM function_block_elements e JOIN function_blocks b USING(function_block_id) WHERE b.lineage_id=%s", (lineage_id,)).fetchall()
        if desired_owners.get(row['element_id']) != row['function_block_id']]
    if removed_members:
        connection.executemany("DELETE FROM function_block_elements WHERE function_block_id=%s AND element_id=%s", removed_members)
    block_nodes, block_rows = [], []
    for item in blocks:
        validate_fields(item, {"id", "x", "y", "elements", "family", "duty", *BLOCK_FIELDS}, "Function Block")
        block_nodes.append({"node_id": item["id"], "lineage_id": lineage_id, "node_type": "function_block"})
        block_rows.append({"function_block_id": item["id"], "lineage_id": lineage_id, **typed_values(item, BLOCK_FIELDS), "x": item.get("x"), "y": item.get("y")})
    _put_nodes(connection, block_nodes)
    upsert_many(connection, 'function_blocks', ('function_block_id',), block_rows)
    for item in blocks:
        elements = [{"element_id": e["id"], "element_kind": e["kind"], "element_key": e.get("key")} for e in item.get("elements") or []]
        _reconcile(connection, "function_block_elements", "function_block_id", item["id"], ("element_id",), elements)
    all_edges = [*(value.get("edges") or []), *(program.get("wires") or [])]
    edge_ids = {e["id"] for e in all_edges}
    if len(edge_ids) != len(all_edges):
        raise ValueError("Graph edge IDs must be unique")
    edge_rows = []
    for item in all_edges:
        validate_fields(item, {"id", "type", "kind", "family", "source", "target", "source_port", "target_port", *EDGE_FIELDS, "items", "execution"}, "edge")
        kind = item.get("kind") or item["type"]
        observed_edge = kind == "watch" and item["target"] in edge_ids
        edge_rows.append({"edge_id": item["id"], "lineage_id": lineage_id, "edge_type": kind, "source_node_id": item["source"], "source_port": item.get("source_port"), "target_node_id": None if observed_edge else item["target"], "target_port": item.get("target_port"), "target_edge_id": item["target"] if observed_edge else None, **typed_values(item, EDGE_FIELDS)})
    # The definition lock is held by the writer. Compare canonical JSON values,
    # not wire JSON strings against the driver's decoded dictionaries.
    if edge_rows:
        columns = tuple(edge_rows[0])
        old_edges = {row['edge_id']: row for row in connection.execute(
            f"SELECT {', '.join(columns)} FROM lineage_edges WHERE edge_id=ANY(%s)", (list(edge_ids),)).fetchall()}
        edge_rows = [row for row in edge_rows if row['edge_id'] not in old_edges
                     or not matches_encoded_row(old_edges[row['edge_id']], row)]
    upsert_many(connection, "lineage_edges", ("edge_id",), edge_rows)
    edge_storage.put_many(connection, all_edges)


def read_many(connection: Any, lineage_ids: list[str]) -> dict[str, dict[str, Any]]:
    result = {lid: {"nodes": [], "edges": [], "function_blocks": [], "program": {"schema": PROGRAM_SCHEMA, "components": [], "wires": []}} for lid in lineage_ids}
    if not result:
        return result
    nodes = active_nodes(connection, lineage_ids)
    component_ids = [n["node_id"] for n in nodes if n["node_type"] != "resident"]
    resident_ids = {n["node_id"] for n in nodes if n["node_type"] == "resident"}
    residents = {r["resident_id"]: decode_times(r, ("created_at", "updated_at")) for r in connection.execute("SELECT resident_id,title,backend,created_at,updated_at FROM residents WHERE resident_id=ANY(%s)", (list(resident_ids),)).fetchall()} if resident_ids else {}
    controls = {row["node_id"]: row["control"] for row in nodes if row["control"]}
    for lid, rid in [(n["lineage_id"], n["node_id"]) for n in nodes if n["node_type"] == "resident"]:
        # Registration publishes the node before the Resident in one transaction.
        # A deferred FK checks the completed pair at commit.
        row = residents.get(rid, {})
        result[lid]["nodes"].append({"id": rid, **{k: v for k, v in row.items() if k != "resident_id" and v is not None}, **controls.get(rid, {})})
    components = {r["node_id"]: decode(r, COMPONENT_FIELDS) for r in connection.execute("SELECT * FROM lineage_components WHERE node_id=ANY(%s)", (component_ids,)).fetchall()} if component_ids else {}
    blocks = {r["function_block_id"]: {"id": r["function_block_id"], **decode(r, BLOCK_FIELDS), "x": r["x"], "y": r["y"], "elements": []} for r in connection.execute("SELECT b.* FROM function_blocks b JOIN lineage_nodes n ON n.node_id=b.function_block_id WHERE b.lineage_id=ANY(%s)", (lineage_ids,)).fetchall()}
    if blocks:
        for row in connection.execute("SELECT * FROM function_block_elements WHERE function_block_id=ANY(%s) ORDER BY element_id", (list(blocks),)).fetchall():
            blocks[row["function_block_id"]]["elements"].append({"id": row["element_id"], "kind": row["element_kind"], "key": row["element_key"]})
    for n in nodes:
        nid = n["node_id"]
        program = result[n["lineage_id"]]["program"]
        if nid in components:
            item = {"id": nid, "kind": n["node_type"], **components[nid], **controls.get(nid, {})}
            program["components"].append(item)
        elif nid in blocks:
            result[n["lineage_id"]]["function_blocks"].append(blocks[nid])
    rows = connection.execute("""SELECT e.* FROM lineage_edges e WHERE e.lineage_id=ANY(%s) ORDER BY e.edge_id""", (lineage_ids,)).fetchall()
    details = edge_storage.read_many(connection, rows)
    for row in rows:
        kind = row["edge_type"]
        wire = kind in WIRE_TYPES
        item = {**_edge_view(row, wire, EDGE_FIELDS), **details.get(row["edge_id"], {})}
        if wire:
            result[row["lineage_id"]]["program"]["wires"].append(item)
        else:
            item["family"] = EDGE_FAMILIES[kind]
            result[row["lineage_id"]]["edges"].append(item)
    for value in result.values():
        value["function_blocks"].sort(key=lambda block: block["id"])
        value["nodes"].sort(key=lambda n: n["id"])
        for name in ("components",):
            value["program"][name].sort(key=lambda n: n["id"])
    return result


def resident_summary_rows(connection: Any, lineage_id: str, node_ids: list[str] | None = None) -> list:
    """Project names in SQL. Keep the home Lineage for Project permission checks."""
    if node_ids == []:
        return []
    selected = " AND n.node_id=ANY(%s)" if node_ids is not None else ""
    params = (lineage_id, "resident") if node_ids is None else (lineage_id, "resident", node_ids)
    return connection.execute(
        f"""SELECT n.node_id AS resident_id,n.lineage_id,r.title,r.personal_owner_id FROM lineage_nodes n
            JOIN residents r ON r.resident_id=n.node_id
            WHERE n.lineage_id=%s AND n.node_type=%s{selected}
            UNION ALL
            SELECT n.node_id,n.lineage_id,r.title,r.personal_owner_id FROM lineage_node_references ref
            JOIN lineage_nodes n USING(node_id) JOIN residents r ON r.resident_id=n.node_id
            WHERE ref.lineage_id=%s AND n.node_type=%s{selected} AND n.lineage_id<>ref.lineage_id
            ORDER BY resident_id""",
        params * 2,
    ).fetchall()


def resident_menu_facts(connection: Any, lineage_id: str, resident_id: str) -> dict:
    """Only direct duties and relation counts. Workflow wires are not graph edges."""
    from . import duty_storage

    duties = connection.execute(
        f"""SELECT b.function_block_id,b.title FROM {duty_storage.TABLE} d
            JOIN function_blocks b USING(function_block_id)
            WHERE b.lineage_id=%s AND d.holder_id=%s ORDER BY b.function_block_id""",
        (lineage_id, resident_id),
    ).fetchall()
    counts = connection.execute(
        """SELECT count(*) FILTER (WHERE target_node_id=%s) AS incoming,
                  count(*) FILTER (WHERE source_node_id=%s) AS outgoing
           FROM lineage_edges WHERE lineage_id=%s AND edge_type=ANY(%s)
           AND (target_node_id=%s OR source_node_id=%s)""",
        (resident_id, resident_id, lineage_id, list(RELATION_TYPES), resident_id, resident_id),
    ).fetchone()
    return {"edge_counts": dict(counts), "function_blocks": [
        {"id": row["function_block_id"], "title": row["title"], "duty": {"holder_id": resident_id}}
        for row in duties
    ]}


def selected_wires(connection: Any, lineage_id: str, wire_ids: list[str]) -> list[dict]:
    if not wire_ids:
        return []
    fields = {key: EDGE_FIELDS[key] for key in ("label", "client_key", "config")}
    rows = connection.execute("""SELECT e.edge_id,e.edge_type,e.source_node_id,e.target_node_id,
        e.source_port,e.target_port,e.label,e.client_key,e.config_json,e.target_edge_id
        FROM lineage_edges e
        WHERE e.lineage_id=%s AND e.edge_id=ANY(%s) AND e.edge_type=ANY(%s)
 ORDER BY e.edge_id""",
        (lineage_id, wire_ids, list(WIRE_TYPES)),
    ).fetchall()
    wires = [_edge_view(row, True, fields) for row in rows]
    return wires


def _edge_view(row, wire, fields):
    result = {"id": row["edge_id"], "kind" if wire else "type": row["edge_type"],
              "source": row["source_node_id"], "target": row["target_node_id"] or row["target_edge_id"],
              **decode(row, fields)}
    for port in ("source_port", "target_port"):
        if row[port] is not None:
            result[port] = row[port]
    return result


def _active_nodes_query(lineage_ids: list[str], node_type: str | None):
    """Home nodes and explicit references must use the same liveness rules."""
    filter_type = " AND n.node_type=%s" if node_type else ""
    params = (lineage_ids, node_type) if node_type else (lineage_ids,)
    return f"""SELECT n.node_id,n.node_type,n.lineage_id,n.control
        FROM lineage_nodes n
        WHERE n.lineage_id=ANY(%s)
          {filter_type}
        UNION ALL
        SELECT n.node_id,n.node_type,ref.lineage_id,n.control
        FROM lineage_node_references ref JOIN lineage_nodes n USING(node_id)
        WHERE ref.lineage_id=ANY(%s) AND n.lineage_id<>ref.lineage_id
          {filter_type}
        """, params * 2


def active_nodes(connection: Any, lineage_ids: list[str], *, node_type: str | None = None) -> list:
    """List active home nodes and explicit cross-Lineage references."""
    return connection.execute(*_active_nodes_query(lineage_ids, node_type)).fetchall()


def resident_counts(connection: Any, lineage_ids: list[str]) -> dict[str, int]:
    query, params = _active_nodes_query(lineage_ids, "resident")
    rows = connection.execute(
        f"SELECT lineage_id, COUNT(*) AS members FROM ({query}) AS active GROUP BY lineage_id", params,
    )
    return {row["lineage_id"]: row["members"] for row in rows}


def active_objects(connection: Any, lineage_id: str) -> dict[str, str]:
    objects = {n['node_id']: ('resident' if n['node_type']=='resident' else
               'function_block' if n['node_type']=='function_block' else 'component')
               for n in active_nodes(connection, [lineage_id])}
    for row in connection.execute('SELECT edge_id,edge_type FROM lineage_edges WHERE lineage_id=%s', (lineage_id,)).fetchall():
        objects[row['edge_id']] = 'wire' if row['edge_type'] in WIRE_TYPES else 'edge'
    return objects


def assert_writable_ids(connection: Any, value: Mapping[str, Any]) -> None:
    program = value.get('program') or {}
    node_ids = [n['id'] for n in program.get('components') or []]
    node_ids.extend(n['id'] for n in value.get('function_blocks') or [])
    node_ids.extend(n['id'] for n in value.get('nodes') or [])
    edge_ids = [e['id'] for e in [*(value.get('edges') or []), *(program.get('wires') or [])]]
    from management_common.portal.database import _database_schema
    from management_portal.resources.deleted_identity_boundary import reject_deleted
    schema = _database_schema("resource_registry")
    boards = blackboard_storage.board_ids(value)
    blocks = {b["id"] for b in value.get("function_blocks", ())}
    residents = {node["id"] for node in value.get("nodes", ())}
    try:
        for kind, ids in (("resident", residents), ("function_block", blocks),
                          ("blackboard", boards), ("node", set(node_ids) - blocks - residents - boards), ("edge", set(edge_ids))):
            reject_deleted(connection,schema,sorted(ids),kind=kind)
    except PermissionError as exc:
        raise ValueError("Cannot reuse a deleted graph identity") from exc


def reattach_retained_edges(connection: Any, lineage_id: str, value: Mapping[str, Any], removed_nodes: Iterable[str]) -> None:
    """Move edges that ``value`` keeps off nodes this same write removes.

    Removing a node retires every edge still attached to it. An edge the new
    definition redirects (a facade's entry wire moved to a member) keeps its
    identity and attached state, so it leaves the node before the removal.
    """
    removed = sorted(set(removed_nodes))
    program = value.get("program") or {}
    edges = {e["id"]: e for e in [*(value.get("edges") or []), *(program.get("wires") or [])]}
    if not removed or not edges:
        return
    rows = connection.execute(
        "SELECT edge_id FROM lineage_edges WHERE lineage_id=%s AND edge_id=ANY(%s) "
        "AND (source_node_id=ANY(%s) OR target_node_id=ANY(%s)) ORDER BY edge_id FOR UPDATE",
        (lineage_id, list(edges), removed, removed)).fetchall()
    for row in rows:
        item = edges[row["edge_id"]]
        if item["source"] in removed or item["target"] in removed:
            continue
        observed_edge = (item.get("kind") or item.get("type")) == "watch" and item["target"] in edges
        connection.execute(
            "UPDATE lineage_edges SET source_node_id=%s, target_node_id=%s, target_edge_id=%s WHERE edge_id=%s",
            (item["source"], None if observed_edge else item["target"],
             item["target"] if observed_edge else None, row["edge_id"]))


def delete_missing(connection: Any, lineage_id: str, current: set[str], desired: set[str], now: str, *, actor: str) -> None:
    from .deletions import remove_graph_objects

    removed = sorted(current - desired)
    if not removed:
        return
    remove_graph_objects(connection, lineage_id, removed, actor=actor, at=now)
    # A departing Project leader reference can still belong to a block in its home Lineage.
    connection.execute("""DELETE FROM function_block_elements e USING function_blocks b
        WHERE b.function_block_id=e.function_block_id AND b.lineage_id=%s AND e.element_id=ANY(%s)""",
        (lineage_id, removed))
    connection.execute('DELETE FROM lineage_layout_positions WHERE lineage_id=%s AND object_id=ANY(%s)', (lineage_id,removed))
    connection.execute("DELETE FROM workspace_handoff_work WHERE lineage_id=%s AND edge_id=ANY(%s)", (lineage_id,removed))


def transfer(connection: Any, source: str, target: str, object_ids: list[str]) -> None:
    """Transfer identities before reconciling either graph, inside the move transaction."""
    if object_ids:
        from management_common.directory.dependencies import prepare_write
        prepare_write(connection)
    connection.execute('UPDATE function_blocks SET lineage_id=%s WHERE lineage_id=%s AND function_block_id=ANY(%s)', (target,source,object_ids))
    # Move the Family before either graph is reconciled. Its removal from the
    # source canvas is a transfer of the existing roster and duty ownership.
    connection.execute("UPDATE template_instances SET lineage_id=%s WHERE lineage_id=%s AND root_function_block_id=ANY(%s)",
                       (target,source,object_ids))
    connection.execute("UPDATE families SET lineage_id=%s WHERE lineage_id=%s AND family_id=ANY(%s)",
                       (target, source, object_ids))
    # move_resident_identities has already committed each Resident's new home
    # and directory projection inside this same membership transaction.
    residents = connection.execute("SELECT node_id,lineage_id FROM lineage_nodes WHERE node_id=ANY(%s) "
                                   "AND node_type='resident' ORDER BY node_id FOR SHARE", (object_ids,)).fetchall()
    if any(row['lineage_id'] != target for row in residents):
        raise ValueError('Resident transfer requires the membership owner')
    connection.execute("UPDATE lineage_nodes SET lineage_id=%s WHERE lineage_id=%s AND node_id=ANY(%s) "
                       "AND node_type<>'resident'", (target, source, object_ids))
    connection.execute("UPDATE lineage_edges SET lineage_id=%s WHERE lineage_id=%s AND edge_id=ANY(%s) "
                       "", (target, source, object_ids))
