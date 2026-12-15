"""Lineage definitions: their rows, layout positions, and the queries over them."""
from __future__ import annotations
from copy import deepcopy

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from management_common.database.time import iso_time
from ..read_snapshot import request_cached
from .. import blackboard_storage, program_work_storage; from ..graph import duty_storage, graph_storage, path_storage as trigger_path_storage, delivery_storage as wire_delivery_storage; from ..family import storage as family_storage; from . import data_runtime as lineage_data_runtime, metadata_storage as lineage_metadata_storage, state_domains as lineage_state_domains
from .data_columns import now_iso_millis
from .data_runtime import RuntimeCASConflict


def _graph_objects(value: Mapping[str, Any]) -> dict[str, str]:
    objects: dict[str, str] = {}
    for kind, collection in (
        ("resident", value.get("nodes")),
        ("edge", value.get("edges")),
    ):
        for raw in collection or []:
            if isinstance(raw, Mapping) and str(raw.get("id") or "").strip():
                objects[str(raw["id"])] = kind
    program = value.get("program") if isinstance(value.get("program"), Mapping) else {}
    for kind, collection in (
        ("component", program.get("components")),
        ("wire", program.get("wires")),
        ("function_block", value.get("function_blocks")),
    ):
        for raw in collection or []:
            if isinstance(raw, Mapping) and str(raw.get("id") or "").strip():
                objects[str(raw["id"])] = kind
    return objects


def _layout_positions(value: Mapping[str, Any]) -> dict[str, tuple[str, float, float]]:
    positions: dict[str, tuple[str, float, float]] = {}
    graph_objects = _graph_objects(value)
    collections: list[object] = [
        value.get("nodes"),
    ]
    program = value.get("program") if isinstance(value.get("program"), Mapping) else {}
    collections.append(program.get("components"))
    for collection in collections:
        for raw in collection or []:
            if not isinstance(raw, Mapping):
                continue
            object_id = str(raw.get("id") or "").strip()
            if not object_id or object_id not in graph_objects:
                continue
            positions[object_id] = (
                graph_objects[object_id],
                float(raw.get("x") or 0),
                float(raw.get("y") or 0),
            )
    return positions


def _read_definitions(connection: Any, lineage_ids: list[str] | None = None) -> list[dict[str, Any]]:
    headers = lineage_metadata_storage.read_many(connection, lineage_ids)
    ids = [row['lineage_id'] for row in headers]
    graphs = graph_storage.read_many(connection, ids)
    family_storage.hydrate_programs(connection, graphs)
    duty_storage.hydrate_programs(connection, graphs)
    positions = {(r['lineage_id'],r['object_id']): (r['x'],r['y']) for r in connection.execute(
        'SELECT * FROM lineage_layout_positions WHERE lineage_id=ANY(%s)', (ids,)).fetchall()}
    result = []
    for header in headers:
        lid = header['lineage_id']
        value = {**header, **graphs[lid]}
        for items in (value['nodes'],value['program']['components']):
            for item in items:
                position = positions.get((lid,item['id']))
                if position is not None:
                    item['x'],item['y'] = position
        result.append(value)
    return result


def _read_definition(connection: Any, lineage_id: str) -> dict[str, Any]:
    values = _read_definitions(connection, [lineage_id])
    if not values:
        raise KeyError(lineage_id)
    return values[0]


def definition_from_connection(connection: Any, lineage_id: str) -> dict[str, Any]:
    return lineage_state_domains.definition_projection(_read_definition(connection, lineage_id))


_writer: ContextVar[str] = ContextVar("lineage_definition_writer", default="")


@contextmanager
def written_by(actor: str) -> Iterator[None]:
    """Attribute the objects a definition write removes to the actor committing it."""
    token = _writer.set(actor)
    try:
        yield
    finally:
        _writer.reset(token)


def write_definition(
    connection: Any,
    lineage_id: str,
    value: MutableMapping[str, Any],
) -> set[str]:
    """Write one Lineage definition; return the Projects whose graph it may change."""
    now = str(value.get("updated_at") or now_iso_millis())
    actor = _writer.get()
    lineage_data_runtime.lock_live_lineage(connection, lineage_id)
    _appoint_missing_leader(connection, value)
    desired = _graph_objects(value)
    current = graph_storage.active_objects(connection, lineage_id)
    from management_portal.resources.deleted_identity_boundary import require_live_identity
    require_live_identity(connection, lineage_id)
    previous_rows = lineage_metadata_storage.read_many(connection, [lineage_id], include_deleted=True)
    previous_row = previous_rows[0] if previous_rows else None
    lineage_metadata_storage.put(connection, lineage_id, dict(value))
    family_storage.store_program(connection, lineage_id, value, now, actor=actor)
    graph_storage.put(connection, lineage_id, value)
    duty_storage.store_program(connection, lineage_id, value)
    graph_storage.delete_missing(connection, lineage_id, set(current), set(desired), now, actor=actor)
    connection.execute('DELETE FROM lineage_layout_positions WHERE lineage_id=%s AND NOT (object_id=ANY(%s))', (lineage_id,list(desired)))
    connection.execute("DELETE FROM workspace_handoff_work WHERE kind='handoff' AND lineage_id=%s AND NOT (edge_id=ANY(%s))", (lineage_id,list(desired)))
    initialize_layout_positions(connection, lineage_id, value)
    return _hierarchy_projects(previous_row, value)


def _appoint_missing_leader(connection: Any, value: MutableMapping[str, Any]) -> None:
    """A Lineage with a Resident always has a Leader (decision_6fc653d55c79).

    An empty seat goes to the earliest-created member; Function Block slot
    Residents only when no ordinary member exists, operator executors never.
    A Project-level Lineage keeps its own stricter Leader rule.
    """
    if str(value.get("leader_resident_id") or "") or (
        (value.get("principal_hierarchy") or {}).get("level") == "project"
    ):
        return
    nodes = {
        str(node.get("id") or ""): node
        for node in value.get("nodes") or []
        if isinstance(node, Mapping)
    }
    if not nodes:
        return
    # The nodes being written are the members: a Resident moving in is
    # still registered in its old Lineage, and one being created has no
    # record yet; it is the newest member.
    rows = connection.execute(
        'SELECT resident_id FROM residents WHERE resident_id = ANY(%s) '
        'ORDER BY created_at, resident_id',
        (sorted(nodes),),
    ).fetchall()
    registered = [str(row["resident_id"]) for row in rows]
    from management_common.state import deletions
    deleted = {r["resource_id"] for r in connection.execute(
        f"SELECT resource_id FROM {deletions.table()} WHERE kind='resident' AND resource_id=ANY(%s)",
        (sorted(nodes),)).fetchall()}
    members = [
        resident_id
        for resident_id in [*registered, *(item for item in nodes if item not in registered)]
        if resident_id not in deleted
    ]
    owned = {e["id"] for b in value.get("function_blocks") or [] for e in b.get("elements") or []}
    ordinary = [item for item in members if item not in owned]
    if ordinary or members:
        value["leader_resident_id"] = (ordinary or members)[0]


def initialize_layout_positions(connection: Any, lineage_id: str, value: Mapping[str, Any]) -> None:
    positions = [(lineage_id, object_id, x, y)
                 for object_id, (_kind, x, y) in _layout_positions(value).items()]
    if positions:
        connection.executemany(
            'INSERT INTO lineage_layout_positions(lineage_id,object_id,x,y) VALUES (%s,%s,%s,%s) '
            'ON CONFLICT(lineage_id,object_id) DO NOTHING', positions,
        )


def _hierarchy_projects(previous: Any | None, value: Mapping[str, Any]) -> set[str]:
    """Projects whose principal graph a Lineage definition write can change.

    A write changes a Project graph when it writes the graph itself or
    changes what makes the Lineage contribute to one: its Project, Leader,
    membership or hierarchy level, including creation.
    """
    after = (
        str(value.get("project_id") or ""),
        str(value.get("leader_resident_id") or ""),
        str(value.get("lineage_membership") or ""),
        str((value.get("principal_hierarchy") or {}).get("level") or ""),
    )
    before = None
    if previous is not None:
        hierarchy = previous.get("principal_hierarchy")
        before = (
            str(previous["project_id"]),
            str(previous["leader_resident_id"]),
            str(previous["lineage_membership"]),
            str((hierarchy if isinstance(hierarchy, dict) else {}).get("level") or ""),
        )
    if before == after and after[3] != "project":
        return set()
    return {after[0], *(() if before is None else (before[0],))}


class LineageDefinitions:
    """Reads and writes of Lineage definitions.

    A write that can change a Project's principal graph re-projects it through
    ``project_graphs`` in the same transaction.
    """

    def __init__(self, database: Any, *, project_graphs: Any) -> None:
        self.database = database
        self.project_graphs = project_graphs
        from management_common.state.notifications import GenerationCache
        self.definition_cache = GenerationCache(max_entries=64)
        self.access_cache = GenerationCache(max_entries=128)
        self.snapshot_cache = GenerationCache(max_entries=64)

    def lineage_listing_records(self, lineage_ids: list[str] | None = None) -> list[dict[str, Any]]:
        with self.database.read() as connection:
            return lineage_metadata_storage.read_many(connection, lineage_ids)

    def lineage_resident_counts(self, lineage_ids: list[str]) -> dict[str, int]:
        if not lineage_ids:
            return {}
        with self.database.read() as connection:
            return graph_storage.resident_counts(connection, lineage_ids)

    def lineage_listing_graph_summaries(self, lineage_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        ids = list(dict.fromkeys(lineage_ids))
        result = {lid: {'lineage_node_ids': [], 'node_count': 0, 'edge_count': 0, 'active_seed_count': 0, 'statuses': {}} for lid in ids}
        if not ids:
            return result
        with self.database.read_transaction() as connection:
            # The graph owns liveness for both home nodes and structural
            # references. Historical references must not resurrect identities
            # that the full graph already excludes.
            rows = sorted(graph_storage.active_nodes(connection, ids, node_type="resident"),
                          key=lambda row: (row['lineage_id'], row['node_id']))
            for row in rows:
                result[row['lineage_id']]['lineage_node_ids'].append(row['node_id'])
            for lid, summary in result.items():
                summary['node_count'] = len(summary['lineage_node_ids'])
                summary['statuses'] = {'idle': summary['node_count']} if summary['node_count'] else {}
            for row in connection.execute("""SELECT e.lineage_id,COUNT(*) n FROM lineage_edges e
                WHERE e.lineage_id=ANY(%s) AND e.edge_type=ANY(%s) GROUP BY e.lineage_id""", (ids,list(graph_storage.RELATION_TYPES))).fetchall():
                result[row['lineage_id']]['edge_count'] = int(row['n'])
            for row in connection.execute("""SELECT n.lineage_id,COUNT(*) n FROM lineage_nodes n JOIN lineage_components c USING(node_id)
                WHERE n.lineage_id=ANY(%s) AND n.node_type='seed' AND COALESCE(c.config_json->>'status','') IN ('active','','0') GROUP BY n.lineage_id""", (ids,)).fetchall():
                result[row['lineage_id']]['active_seed_count'] = int(row['n'])
        return result

    def all_lineages(self) -> list[dict[str, Any]]:
        with self.database.read_transaction() as connection:
            values = _read_definitions(connection)
        return [lineage_state_domains.definition_projection(value) for value in values]

    def lineage_definition(self, lineage_id: str) -> dict[str, Any]:
        from management_common.state.notifications import generations

        from ..read_snapshot import display_read

        # Membership can move without advancing the graph or layout revision.
        cached = display_read(self.database)
        with self.database.snapshot() as connection:
            if not cached:
                return definition_from_connection(connection, lineage_id)
            version = connection.execute("""SELECT revision,layout_revision FROM lineages
                WHERE lineage_id=%s""", (lineage_id,)).fetchone()
            if version is None:
                raise KeyError(lineage_id)
            dependency = f"{self.database.schema}:snapshot:{lineage_id}"
            value = self.definition_cache.read(
                (lineage_id, version["revision"], version["layout_revision"]), (dependency,),
                lambda: _read_definition(connection, lineage_id), clock=generations(self.database.dsn))
            return lineage_state_domains.definition_projection(value)

    def watches_message(self, lineage_id: str, resident_id: str, event_type: str) -> bool:
        """Check the indexed watch edge before scheduling a single arrival."""
        with self.database.read() as connection:
            return connection.execute("""
                SELECT 1 FROM lineage_edges e
                JOIN lineage_nodes n ON n.node_id=e.source_node_id AND n.lineage_id=e.lineage_id
                JOIN lineage_components c ON c.node_id=n.node_id
                WHERE e.lineage_id=%s AND e.target_node_id=%s AND e.edge_type='watch'
                  AND n.node_type='event_source' AND c.config_json->>'event_type'=%s
                LIMIT 1
            """, (lineage_id, resident_id, event_type)).fetchone() is not None

    @staticmethod
    def lock_definition_row(connection: Any, lineage_id: str) -> bool:
        """Serialize admission with graph writes without reconstructing the graph."""
        return connection.execute(
            'SELECT 1 FROM lineages WHERE lineage_id=%s FOR NO KEY UPDATE', (lineage_id,),
        ).fetchone() is not None

    def admit_effect(self, connection: Any, lineage_id: str, effect_id: str) -> bool:
        # Use a new statement after the lock so a concurrent deletion is visible.
        if not self.lock_definition_row(connection, lineage_id):
            return False
        return connection.execute(
            "SELECT 1 FROM lineage_nodes WHERE lineage_id=%s AND node_id=%s AND node_type='effect'",
            (lineage_id, effect_id),
        ).fetchone() is not None

    def lock_lineage_definition(self, lineage_id: str) -> dict[str, Any] | None:
        """The committed definition, its Lineage row held until this transaction ends.

        Called inside the transaction that commits a definition write, so
        writes on one Lineage merge one after another for the duration of
        their commit only; None when the Lineage does not exist yet.
        """

        def read(connection: Any) -> dict[str, Any] | None:
            if not self.lock_definition_row(connection, lineage_id):
                return None
            return definition_from_connection(connection, lineage_id)

        return self.database.write(read)

    @request_cached
    def lineage_id_for_object(self, object_id: str) -> str:
        """Lineage that currently holds a graph object (component, wire, edge or block)."""

        with self.database.read() as connection:
            row = connection.execute(
                "SELECT n.lineage_id FROM lineage_nodes n LEFT JOIN residents r ON r.resident_id=n.node_id WHERE n.node_id=%s  UNION ALL SELECT lineage_id FROM lineage_edges WHERE edge_id=%s",
                (object_id,object_id),
            ).fetchone()
        return str(row["lineage_id"]) if row is not None else ""

    def lineage_revision(self, lineage_id: str) -> int:
        """Current definition version of one Lineage (its revision)."""

        with self.database.read() as connection:
            row = connection.execute(
                'SELECT revision FROM lineages WHERE lineage_id=%s', (lineage_id,),
            ).fetchone()
        if row is None:
            raise KeyError(lineage_id)
        return int(row["revision"])

    @request_cached
    def lineage_access_records(self, lineage_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
        from management_common.state.notifications import generations

        from ..read_snapshot import display_read

        ids = tuple(dict.fromkeys(lineage_ids)) if lineage_ids is not None else None
        # A command can follow a membership change before its notification arrives.
        if not display_read(self.database):
            return self._access_records(ids)
        prefix = f"{self.database.schema}:snapshot:"
        keys = (prefix + "*",) if ids is None else tuple(prefix + rid for rid in ids)
        return deepcopy(self.access_cache.read(ids, keys, lambda: self._access_records(ids),
                                               clock=generations(self.database.dsn)))

    def _access_records(self, lineage_ids):
        with self.database.read_transaction() as connection:
            records = lineage_metadata_storage.read_many(connection, list(lineage_ids) if lineage_ids is not None else None)
            ids = [row['lineage_id'] for row in records]
            members = defaultdict(list)
            for row in connection.execute("""
                SELECT n.lineage_id,n.node_id FROM lineage_nodes n
                JOIN residents r ON r.resident_id=n.node_id
                WHERE n.node_type='resident' AND n.lineage_id=ANY(%s)
                UNION SELECT ref.lineage_id,ref.node_id FROM lineage_node_references ref
                JOIN residents r ON r.resident_id=ref.node_id
                WHERE ref.lineage_id=ANY(%s)
            """, (ids,ids)).fetchall():
                members[row['lineage_id']].append(row['node_id'])
            return [{**row, 'lineage_node_ids': sorted(members[row['lineage_id']])} for row in records]

    def program_resident_observers(self, resident_id: str, event_type: str) -> dict[str, list[str]]:
        """Locate observers using graph relations, without loading definitions."""
        with self.database.read() as connection:
            return terminal_observers(connection, resident_id, event_type)

    def upsert_layout_positions(
        self,
        lineage_id: str,
        positions: Iterable[Mapping[str, Any]],
        *,
        updated_at: str,
    ) -> dict[str, Any]:
        requested = [dict(item) for item in positions]

        def write(connection: Any) -> dict[str, Any]:
            # Definition commits lock the Lineage before its layout rows.
            # Keep that order and serialize the layout revision read/increment.
            lineage = connection.execute(
                'SELECT revision, layout_revision, layout_updated_at FROM lineages WHERE lineage_id=%s FOR NO KEY UPDATE',
                (lineage_id,),
            ).fetchone()
            if lineage is None:
                raise KeyError(lineage_id)
            active = graph_storage.active_objects(connection, lineage_id)
            applied: list[dict[str, Any]] = []
            missing: list[str] = []
            for item in requested:
                object_id = str(item["object_id"])
                kind = active.get(object_id)
                if kind is None:
                    missing.append(object_id)
                    continue
                x, y = float(item["x"]), float(item["y"])
                if kind == "function_block":
                    connection.execute(
                        'UPDATE function_blocks SET x=%s,y=%s WHERE function_block_id=%s AND lineage_id=%s',
                        (x,y,object_id,lineage_id),
                    )
                    applied.append({"object_id":object_id,"object_kind":kind,"x":x,"y":y})
                    continue
                connection.execute(
                    'INSERT INTO lineage_layout_positions(lineage_id,object_id,x,y) VALUES (%s,%s,%s,%s) ON CONFLICT(lineage_id,object_id) DO UPDATE SET x=excluded.x,y=excluded.y WHERE (lineage_layout_positions.x,lineage_layout_positions.y) IS DISTINCT FROM (excluded.x,excluded.y)',
                    (lineage_id, object_id, x, y),
                )
                applied.append({
                    "object_id": object_id,
                    "object_kind": kind,
                    "x": x,
                    "y": y,
                })
            layout_revision = int(lineage["layout_revision"])
            if applied:
                layout_revision += 1
                connection.execute(
                    'UPDATE lineages SET layout_revision=%s, layout_updated_at=%s WHERE lineage_id=%s',
                    (layout_revision, updated_at, lineage_id),
                )
            return {
                "lineage_id": lineage_id,
                "revision": int(lineage["revision"]),
                "layout_revision": layout_revision,
                "layout_updated_at": (
                    updated_at if applied else (iso_time(lineage["layout_updated_at"]) or "")
                ),
                "applied": applied,
                "missing_object_ids": missing,
            }

        return self.database.write(write)

    def put_lineage_definition(
        self,
        lineage_id: str,
        value: MutableMapping[str, Any],
        initial_runtime: Mapping[str, Any],
    ) -> None:
        def write(connection: Any) -> None:
            self.project_graphs.synchronize(
                connection, write_definition(connection, lineage_id, value),
            )
            exists = connection.execute(
                'SELECT 1 FROM lineages WHERE lineage_id=%s AND runtime_revision IS NOT NULL', (lineage_id,)
            ).fetchone()
            if exists is None:
                lineage_data_runtime.write_runtime(connection, lineage_id, initial_runtime)

        self.database.write(write)

    def remove_lineage(self, lineage_id: str, *, deleted_by: str) -> None:
        def write(connection: Any) -> None:
            lineage_data_runtime.lock_live_lineage(connection, lineage_id)
            from .definition_versions import check_definition_version
            check_definition_version(connection, lineage_id)
            from ..domain_ports import graph_retirement_port
            graph_retirement_port.ensure_deletion_can_settle(lineage_id)
            projects = self.project_graphs.lineage_projects(connection, [lineage_id])
            deleted_at = now_iso_millis()
            from ..directory_owner import delete_folder
            from .storage import lineage_folders
            from ..graph.deletions import deletion_scope, remove_graph_objects
            from management_portal.resources.directory.registrations import record_removal
            lineage = connection.execute("SELECT title,project_id FROM lineages WHERE lineage_id=%s FOR UPDATE",
                                         (lineage_id,)).fetchone()
            if connection.execute("SELECT 1 FROM lineage_nodes n JOIN residents r ON r.resident_id=n.node_id "
                                  "WHERE n.lineage_id=%s LIMIT 1", (lineage_id,)).fetchone():
                raise ValueError("Retire the member Residents before removing their Lineage")
            with deletion_scope(connection):
                record_removal(connection, "lineage", lineage_id, actor=deleted_by, title=lineage["title"] or "",
                               parent_id=lineage["project_id"] or "", project_id=lineage["project_id"] or "", deleted_at=deleted_at)
                delete_folder(connection, table="lineages", identity=lineage_id,
                              folder=lineage_folders([lineage_id], connection=connection)[lineage_id], actor=deleted_by)
                from ..family import relay_storage
                relay_storage.purge_lineage(connection, lineage_id)
                family_storage.store_program(connection, lineage_id, {"function_blocks": [], "updated_by": deleted_by}, deleted_at)
                owned = connection.execute("""SELECT node_id AS id FROM lineage_nodes WHERE lineage_id=%s
                    UNION ALL SELECT edge_id FROM lineage_edges WHERE lineage_id=%s""", (lineage_id,lineage_id))
                remove_graph_objects(connection, lineage_id, [r["id"] for r in owned.fetchall()],
                                     actor=deleted_by, at=deleted_at, include_residents=True)
            for path in connection.execute(
                "SELECT trigger_path_id FROM trigger_path_work WHERE lineage_id=%s ORDER BY trigger_path_id",
                (lineage_id,),
            ).fetchall():
                trigger_path_storage.cancel(connection, path["trigger_path_id"], at=deleted_at)
            for table in (*program_work_storage.COLUMNS, *wire_delivery_storage.COLUMNS, "lineage_shared_state"):
                connection.execute(f'DELETE FROM {table} WHERE lineage_id=%s', (lineage_id,))
            blackboard_storage.clear_entries(connection, lineage_id)
            connection.execute('DELETE FROM lineages WHERE lineage_id=%s', (lineage_id,))
            self.project_graphs.synchronize(connection, projects)
        self.database.write(write)

    def held_duties(self, holder_id: str) -> list[dict[str, Any]]:
        with self.database.read() as connection:
            return duty_storage.held_by(connection, holder_id)

    def lineage_ids_for_resident(self, resident_id: str) -> list[str]:
        with self.database.read() as connection:
            rows = connection.execute(
                '\n                SELECT n.lineage_id FROM residents r JOIN lineage_nodes n ON n.node_id=r.resident_id WHERE r.resident_id=%s\n                ORDER BY lineage_id\n                ',
                (resident_id,),
            ).fetchall()
        return [str(row["lineage_id"]) for row in rows]

    def lineage_snapshot(
        self,
        lineage_id: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Read definition and runtime from one PostgreSQL snapshot."""

        from management_common.portal.database import _database_schema
        from management_common.state.notifications import generations
        from ..read_snapshot import display_read

        def load():
            with self.database.snapshot() as connection:
                graph = _read_definition(connection, lineage_id)
                runtime = lineage_data_runtime.runtime_from_connection(connection, lineage_id)
            return graph, runtime

        if not display_read(self.database):
            graph, runtime = load()
            return lineage_state_domains.definition_projection(graph), runtime
        graph_key = f"{self.database.schema}:snapshot:{lineage_id}"
        agent = _database_schema("agent")

        def dependencies(pair):
            return (graph_key, *(f"{agent}:observation:{node['id']}" for node in pair[0]["nodes"]))

        graph, runtime = deepcopy(self.snapshot_cache.read_dynamic(
            lineage_id, (graph_key, f"{agent}:observation:*"), load, dependencies, clock=generations(self.database.dsn)))
        return lineage_state_domains.definition_projection(graph), runtime


def terminal_observers(connection, resident_id, event_type):
    rows = connection.execute("""
        SELECT n.lineage_id, n.node_id
        FROM lineage_nodes n JOIN lineage_components c ON c.node_id=n.node_id
        JOIN lineages l ON l.lineage_id=n.lineage_id
        WHERE n.node_type='event_source'
          AND NOT EXISTS (SELECT 1 FROM lineage_program_work w
              WHERE w.lineage_id=n.lineage_id AND w.collection='event_sources' AND w.key=n.node_id
                AND w.payload->>'paused'='true')
          AND lower(c.config_json->>'event_type')=%s
          AND (c.config_json->>'resident_scope'='system'
            OR EXISTS (SELECT 1 FROM lineage_edges e WHERE e.lineage_id=n.lineage_id
        AND e.edge_type='watch'
        AND e.target_node_id=%s AND e.source_node_id=n.node_id)
            OR (c.config_json->>'resident_scope'='lineage' AND (
        EXISTS (SELECT 1 FROM lineage_nodes m WHERE m.lineage_id=n.lineage_id
            AND m.node_id=%s AND m.node_type='resident')
        OR EXISTS (SELECT 1 FROM lineage_node_references r
            WHERE r.lineage_id=n.lineage_id AND r.node_id=%s))))
        ORDER BY n.lineage_id,n.node_id
    """, (str(event_type or '').strip().lower(), *([str(resident_id or '').strip().lower()]*3))).fetchall()
    result: dict[str, list[str]] = {}
    for row in rows:
        result.setdefault(row['lineage_id'], []).append(row['node_id'])
    return result
