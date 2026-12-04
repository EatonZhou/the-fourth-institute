"""Transaction-versioned cache of canonical graph and relation data, before actor projection."""

from collections import OrderedDict
from copy import deepcopy
from threading import Lock

from psycopg import sql


class SnapshotCache:
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = Lock()

    def read(self, key, version, load):
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None and entry[0] == version:
                self.entries.move_to_end(key)
                value = entry[1]
            else:
                value = None
        if value is None:
            value = load()
            with self.lock:
                self.entries[key] = (version, value)
                self.entries.move_to_end(key)
                if len(self.entries) > 64:
                    self.entries.popitem(last=False)
        return deepcopy(value)


def versions(connection, lineage_id):
    row = connection.execute(
        """
        SELECT revision,layout_revision,runtime_revision,current_setting('transaction_read_only') AS readonly,
          (SELECT array_agg(v.version ORDER BY v.bucket) FROM lineage_snapshot_versions v
           WHERE v.lineage_id=l.lineage_id AND v.domain='graph') AS graph,
          (SELECT array_agg(v.version ORDER BY v.bucket) FROM lineage_snapshot_versions v
           WHERE v.lineage_id=l.lineage_id AND v.domain='runtime') AS runtime
        FROM lineages l WHERE lineage_id=%s AND deleted_at IS NULL
    """,
        (lineage_id,),
    ).fetchone()
    if row is None:
        raise KeyError(lineage_id)
    if row["readonly"] != "on":
        return None
    graph = row["revision"], row["layout_revision"], row["graph"]
    return graph, (graph, row["runtime_revision"], row["runtime"])


def install(connection, schema):
    if connection.execute(
        "SELECT to_regclass(current_schema() || '.lineage_snapshot_versions')"
    ).fetchone()[0]:
        return
    connection.execute("""CREATE TABLE lineage_snapshot_versions(
        lineage_id text NOT NULL, domain text NOT NULL, bucket integer NOT NULL, version bigint NOT NULL,
        PRIMARY KEY(lineage_id,domain,bucket))""")
    from .release_snapshot import _GRAPH_COLUMNS

    # Each statement touches only the Lineages reached by the changed rows.
    # Graph snapshots include cross-Lineage Resident references and creation roles.
    sources = {table: "graph" for table in _GRAPH_COLUMNS}
    sources.update(
        resident_creation_operations="graph",
        workspace_handoff_work="runtime",
        context_absorption_work="runtime",
        conversation_input_states="runtime",
    )
    for table, domain in sources.items():
        cols = _GRAPH_COLUMNS.get(table, ())
        if table in ("residents", "conversation_input_states"):
            key = "resident_id"
        elif "node_id" in cols and table != "lineage_node_references":
            key = "node_id"
        elif "lineage_id" in cols or table in (
            "resident_creation_operations",
            "workspace_handoff_work",
            "context_absorption_work",
        ):
            key = "lineage_id"
        else:
            key = cols[0]
        for event, aliases in [
            ("INSERT", ("newrows",)),
            ("DELETE", ("oldrows",)),
            ("UPDATE", ("newrows", "oldrows")),
        ]:
            selects = []
            for alias in aliases:
                if table == "conversation_input_states":
                    predicate = " WHERE state='failed'"
                elif table == "resident_creation_operations":
                    predicate = (
                        " WHERE starts_with(creation_key,'personal-phone-assistant:')"
                    )
                else:
                    predicate = ""
                selects.append(f"SELECT {key} AS id FROM {alias}{predicate}")
            changed = " UNION ".join(selects)
            if key == "lineage_id":
                homes = "SELECT id AS lineage_id FROM changed"
            elif key in ("resident_id", "node_id"):
                homes = (
                    "SELECT n.lineage_id FROM lineage_nodes n JOIN changed c ON c.id=n.node_id "
                    "UNION SELECT r.lineage_id FROM lineage_node_references r JOIN changed c ON c.id=r.node_id"
                )
                if table == "lineage_nodes":
                    homes += "".join(
                        f" UNION SELECT lineage_id FROM {a}" for a in aliases
                    )
            else:
                owner = {
                    "family_id": "families",
                    "function_block_id": "function_blocks",
                    "edge_id": "lineage_edges",
                    "fragment_id": "lineage_fragments",
                }[key]
                homes = (
                    f"SELECT o.lineage_id FROM {owner} o JOIN changed c ON o.{key}=c.id"
                )
            name = sql.Identifier(f"snapshot_{table}_{event.lower()}")
            connection.execute(
                sql.SQL(f"""
                CREATE FUNCTION {{}}() RETURNS trigger LANGUAGE plpgsql SET search_path TO {{}} AS $$
                BEGIN
                    WITH changed AS ({changed}), homes AS ({homes})
                    INSERT INTO lineage_snapshot_versions AS v SELECT DISTINCT lineage_id,'{domain}',
                        mod(pg_backend_pid(),64), pg_current_xact_id()::text::bigint FROM homes
                    ON CONFLICT(lineage_id,domain,bucket) DO UPDATE SET version=excluded.version
                    WHERE v.version<>excluded.version;
                    RETURN NULL;
                END $$""").format(name, sql.Identifier(schema))
            )
            refs = " ".join(
                ("NEW TABLE AS newrows" if a == "newrows" else "OLD TABLE AS oldrows")
                for a in aliases
            )
            connection.execute(
                sql.SQL(
                    f"CREATE TRIGGER {{}} AFTER {event} ON {{}} REFERENCING {refs} "
                    "FOR EACH STATEMENT EXECUTE FUNCTION {}()"
                ).format(name, sql.Identifier(table), name)
            )
