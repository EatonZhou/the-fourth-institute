from __future__ import annotations

import hashlib
import threading

from management_common.portal.database import _database_schema, portal_database


STEP_COLUMNS = {"event": "event_source_id", "effect": "effect_id",
                "target": "target_wire_id", "invoke": "event_wire_id"}
_STORE = None
_STORES_LOCK = threading.Lock()


def get_workflow_binding_store():
    global _STORE
    with _STORES_LOCK:
        if _STORE is None:
            _STORE = WorkflowBindingStore()
        return _STORE


class WorkflowBindingConflict(RuntimeError):
    pass


def create_schema(connection):
    connection.execute(
        "CREATE TABLE IF NOT EXISTS workflow_bindings ("
        "lineage_id TEXT NOT NULL, resident_id TEXT NOT NULL, name TEXT NOT NULL, "
        "event_source_id TEXT NOT NULL, effect_id TEXT NOT NULL, "
        "target_wire_id TEXT NOT NULL, event_wire_id TEXT NOT NULL, "
        "version BIGINT NOT NULL, "
        # SHA-256 of the prompt the workflow last wrote into its Effect.
        "prompt_sha256 TEXT, "
        "PRIMARY KEY(lineage_id, resident_id, name))"
    )
    # Deletion and moves address a Resident independently of its old Lineage.
    connection.execute('CREATE INDEX IF NOT EXISTS workflow_bindings_resident_idx '
                       'ON workflow_bindings(resident_id)')


def _require_live_owner(connection, lineage_id, resident_id):
    from management_portal.resources.deleted_identity_boundary import reject_deleted
    schema = _database_schema("resource_registry")
    reject_deleted(connection, schema, [lineage_id], kind="lineage")
    reject_deleted(connection, schema, [resident_id], kind="resident")


def retired_lineage_bindings(connection, lineage_ids, *, lock=False):
    """Resolve only rows whose stored home was retired. Preserve complete, moved workflows."""
    society = '"' + _database_schema("society") + '"'
    bindings = '"' + _database_schema("workbenches") + '".workflow_bindings'
    return connection.execute(f"""
        SELECT w.*, n.lineage_id AS current_home,
               (src.node_id IS NOT NULL OR fx.node_id IS NOT NULL OR
                target.edge_id IS NOT NULL OR event.edge_id IS NOT NULL) AS surviving_steps,
               (src.node_type='event_source' AND fx.node_type='effect' AND
                src.lineage_id=n.lineage_id AND fx.lineage_id=n.lineage_id AND
                target.lineage_id=n.lineage_id AND event.lineage_id=n.lineage_id AND
                target.edge_type='target' AND target.source_node_id=w.effect_id AND target.target_node_id=w.resident_id AND
                event.edge_type='route' AND event.source_node_id=w.event_source_id AND event.target_node_id=w.effect_id)
                AS complete,
               EXISTS(SELECT 1 FROM {bindings} other WHERE other.lineage_id<>w.lineage_id
                      AND other.resident_id=w.resident_id AND other.name=w.name) AS ambiguous
        FROM {bindings} w
        LEFT JOIN {society}.lineage_nodes n ON n.node_id=w.resident_id AND n.node_type='resident'
        LEFT JOIN {society}.lineage_nodes src ON src.node_id=w.event_source_id
        LEFT JOIN {society}.lineage_nodes fx ON fx.node_id=w.effect_id
        LEFT JOIN {society}.lineage_edges target ON target.edge_id=w.target_wire_id
        LEFT JOIN {society}.lineage_edges event ON event.edge_id=w.event_wire_id
        WHERE w.lineage_id=ANY(%s) ORDER BY w.lineage_id,w.resident_id,w.name
        {"FOR UPDATE OF w" if lock else ""}
    """, (lineage_ids,)).fetchall()


def binding_destination(row):
    if not row["current_home"] or not row["surviving_steps"]:
        return None
    if row["ambiguous"] or not row["complete"] or row["current_home"] == row["lineage_id"]:
        raise WorkflowBindingConflict("Cannot identify the moved workflow: " + row["resident_id"] + "/" + row["name"])
    return row["current_home"]


def cleanup_deleted_lineages(objects, cause):
    database = get_workflow_binding_store().database
    with database.transaction() as c:
        repair_retired_lineages(c, [obj["resource_id"] for obj in objects])


def repair_retired_lineages(c, lineage_ids):
    table = '"' + _database_schema("workbenches") + '".workflow_bindings'
    for row in retired_lineage_bindings(c, lineage_ids, lock=True):
        destination = binding_destination(row)
        pk = (row["lineage_id"], row["resident_id"], row["name"], row["version"])
        match = " WHERE lineage_id=%s AND resident_id=%s AND name=%s AND version=%s"
        if destination:
            _require_live_owner(c, destination, row["resident_id"])
            cursor = c.execute(f"UPDATE {table} SET lineage_id=%s,version=version+1" + match, (destination, *pk))
        else:
            cursor = c.execute(f"DELETE FROM {table}" + match, pk)
        if cursor.rowcount != 1:
            raise WorkflowBindingConflict("Workflow changed during Lineage retirement")


class WorkflowBindingStore:
    def __init__(self):
        self.database = portal_database(schema="workbenches")

    def install(self):
        with self.database.install_schema() as connection:
            create_schema(connection)

    def lineage_lock(self, lineage_id: str):
        digest = hashlib.sha256(("workflow-lineage:" + lineage_id).encode()).digest()
        return self.database.advisory_lock(int.from_bytes(digest[:8], "big", signed=True))

    def get(self, lineage_id: str, resident_id: str, name: str) -> dict | None:
        with self.database.read_current() as connection:
            row = connection.execute(
                'SELECT * FROM workflow_bindings WHERE lineage_id=%s AND resident_id=%s AND name=%s',
                (lineage_id, resident_id, name),
            ).fetchone()
        if row is None:
            return None
        state = {key: row[key] for key in ("lineage_id", "resident_id", "name", "version")}
        state["steps"] = {label: row[column] for label, column in STEP_COLUMNS.items() if row[column]}
        if row["prompt_sha256"]:
            state["prompt_sha256"] = row["prompt_sha256"]
        return state

    def for_resident(self, lineage_id: str, resident_id: str) -> list[dict]:
        with self.database.read_current() as connection:
            rows = connection.execute(
                'SELECT name FROM workflow_bindings WHERE lineage_id=%s AND resident_id=%s',
                (lineage_id, resident_id),
            ).fetchall()
        return [state for row in rows if (state := self.get(lineage_id, resident_id, row['name']))]

    def delivery_bindings(self, resident_ids: list[str]) -> list[dict]:
        """Batch read the existing application-owned role registrations, including detached wires."""
        if not resident_ids:
            return []
        with self.database.read_current() as connection:
            rows = connection.execute(
                'SELECT resident_id,lineage_id,name,event_source_id,effect_id FROM workflow_bindings WHERE resident_id=ANY(%s)',
                (resident_ids,),
            ).fetchall()
        return [dict(row) for row in rows]

    def save(self, state: dict) -> None:
        identity = tuple(state[key] for key in ("lineage_id", "resident_id", "name"))
        steps = state.get("steps", {})
        if any(not isinstance(value, str) or not value for value in identity):
            raise ValueError("Workflow binding identity is required")
        if set(steps) - STEP_COLUMNS.keys() or any(
            not isinstance(value, str) or not value or len(value) > 128 for value in steps.values()
        ):
            raise ValueError("Workflow steps must contain object IDs")
        prompt_sha256 = state.get("prompt_sha256") or None
        if prompt_sha256 is not None and (not isinstance(prompt_sha256, str) or len(prompt_sha256) != 64):
            raise ValueError("Workflow prompt digest must be a SHA-256 hex digest")
        version = state.get("version", 0)
        values = tuple(steps.get(label, "") for label in STEP_COLUMNS) + (prompt_sha256, version + 1)
        with self.database.transaction() as connection:
            _require_live_owner(connection, identity[0], identity[1])
            if version == 0:
                cursor = connection.execute(
                    'INSERT INTO workflow_bindings (lineage_id, resident_id, name, event_source_id, effect_id, target_wire_id, event_wire_id, prompt_sha256, version) '
                    'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT(lineage_id, resident_id, name) DO NOTHING', identity + values,
                )
            else:
                cursor = connection.execute(
                    'UPDATE workflow_bindings SET event_source_id=%s, effect_id=%s, target_wire_id=%s, event_wire_id=%s, prompt_sha256=%s, version=%s WHERE lineage_id=%s AND resident_id=%s AND name=%s AND version=%s',
                    values + identity + (version,),
                )
            if cursor.rowcount != 1:
                raise WorkflowBindingConflict("Workflow binding changed; reload before continuing")
        state["version"] = version + 1

    def follow_moved_resident(self, lineage_id: str, resident_id: str, name: str, graph: dict) -> dict | None:
        """Rebind a complete workflow only after its original objects moved with its Resident."""
        with self.database.transaction() as connection:
            _require_live_owner(connection, lineage_id, resident_id)
            rows = connection.execute(
                'SELECT * FROM workflow_bindings WHERE resident_id=%s AND name=%s FOR UPDATE',
                (resident_id, name),
            ).fetchall()
            if not rows:
                return None
            if len(rows) != 1:
                raise WorkflowBindingConflict("Resident has ambiguous workflow bindings")
            row = rows[0]
            program = graph.get("program") or {}
            components = {item["id"] for item in program.get("components", [])}
            wires = {item["id"]: item for item in program.get("wires", [])}
            target = wires.get(row["target_wire_id"], {})
            event = wires.get(row["event_wire_id"], {})
            if (graph.get("lineage_id") != lineage_id
                    or resident_id not in {node["id"] for node in graph.get("nodes", [])}
                    or not {row["event_source_id"], row["effect_id"]}.issubset(components)
                    or target.get("kind") != "target" or target.get("source") != row["effect_id"]
                    or target.get("target") != resident_id
                    or event.get("kind") != "route" or event.get("source") != row["event_source_id"]
                    or event.get("target") != row["effect_id"]):
                raise WorkflowBindingConflict("Move the complete workflow with its Resident before rebinding")
            connection.execute(
                'UPDATE workflow_bindings SET lineage_id=%s, version=version+1 '
                'WHERE lineage_id=%s AND resident_id=%s AND name=%s',
                (lineage_id, row["lineage_id"], resident_id, name),
            )
        return self.get(lineage_id, resident_id, name)

    def forget_residents(self, resident_ids: list[str]) -> int:
        """Drop deleted Residents' bindings; their graph objects went with them."""
        with self.database.transaction() as connection:
            return connection.execute(
                'DELETE FROM workflow_bindings WHERE resident_id = ANY(%s)', (list(resident_ids),),
            ).rowcount
