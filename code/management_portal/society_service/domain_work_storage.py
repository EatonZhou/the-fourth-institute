"""Private row mechanics for the explicitly owned Lineage work repositories.

Each repository has a fixed table and key. Callers cannot invent namespaces;
the owning module validates its document and controls its lifetime. Empty work
is removed in the same transaction as its completion record.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from copy import deepcopy
from functools import cached_property

from management_common.json_columns import json_text
from management_common.location_records import located_record


TABLES = {
    "effect_work": ("activation_key", "checkpoint_json"),
    "lineage_move_operations": ("operation_id", "operation_json"),
    "resident_creation_operations": ("creation_key", "operation_json"),
    "resident_mailbox_progress": ("resident_id", "progress_json"),
    "lineage_shared_state": (None, "cells_json"),
    "lineage_human_notifications": (None, "notifications_json"),
    "lineage_resource_projection": (None, "projection_json"),
}
COLUMNS = {table: ("lineage_id", *((key,) if key else ()), payload)
           for table, (key, payload) in TABLES.items()}


def list_work(connection, table, lineage_id):
    key, payload = TABLES[table]
    if not key:
        raise ValueError("Singleton repository has no keyed collection")
    rows = connection.execute(
        f"SELECT {key},{payload} FROM {table} WHERE lineage_id=%s ORDER BY {key}",
        (lineage_id,),
    ).fetchall()
    return {row[key]: located_record(row[payload]) for row in rows}


def create_schema(connection):
    for table, (key, payload) in TABLES.items():
        if table == "lineage_human_notifications":
            connection.execute("CREATE TABLE lineage_human_notifications(lineage_id text REFERENCES lineages ON DELETE CASCADE, "
                               "notifications_json jsonb NOT NULL, CHECK(lineage_id IS NULL OR lineage_id<>''))")
            connection.execute("CREATE UNIQUE INDEX human_notification_scope ON lineage_human_notifications((coalesce(lineage_id,'')))")
            continue
        reference = " REFERENCES lineages(lineage_id) ON DELETE CASCADE"
        key_ref = " REFERENCES residents(resident_id) ON DELETE CASCADE" if table == "resident_mailbox_progress" else ""
        keys = "lineage_id" + ("," + key if key else "")
        connection.execute(
            f"CREATE TABLE {table}(lineage_id TEXT NOT NULL{reference}, "
            + (f"{key} TEXT NOT NULL{key_ref}, " if key else "")
            + f"{payload} JSONB NOT NULL, PRIMARY KEY({keys}))"
        )
        if key:
            connection.execute(f"CREATE INDEX {table}_key_idx ON {table}({key})")


class WorkRepository:
    def __init__(self, database, table):
        self.database = database
        self.table = table
        self.key, self.payload = TABLES[table]

    def _identity(self, lineage_id, key):
        if not lineage_id or (self.key and not key) or (not self.key and key is not None):
            raise ValueError(f"Invalid {self.table} identity")
        return (lineage_id, key) if self.key else (lineage_id,)

    @property
    def _where(self):
        return "lineage_id=%s" + (f" AND {self.key}=%s" if self.key else "")

    def get(self, lineage_id, key=None):
        with self.database.read() as connection:
            row = connection.execute(f"SELECT {self.payload} FROM {self.table} WHERE {self._where}",
                                     self._identity(lineage_id, key)).fetchone()
        return located_record(row[self.payload]) if row else {}

    def list(self, lineage_id):
        with self.database.read() as connection:
            return list_work(connection, self.table, lineage_id)

    def by_keys(self, keys):
        if not self.key:
            raise ValueError("Singleton repository has no keyed collection")
        with self.database.read() as connection:
            rows = connection.execute(f"SELECT {self.key},{self.payload} FROM {self.table} WHERE {self.key}=ANY(%s)", (list(set(keys)),)).fetchall()
        return {row[self.key]: located_record(row[self.payload]) for row in rows}

    def lineage_id(self, key):
        if not self.key:
            raise ValueError("Singleton repository has no keyed collection")
        with self.database.read() as connection:
            rows = connection.execute(f"SELECT lineage_id FROM {self.table} WHERE {self.key}=%s", (key,)).fetchall()
        if len(rows) > 1:
            raise ValueError(f"Ambiguous {self.table} identity: {key}")
        return rows[0]["lineage_id"] if rows else ""

    def delete(self, lineage_id, key=None):
        with self.transaction(lineage_id, key) as state:
            state.clear()

    @contextmanager
    def transaction(self, lineage_id, key=None):
        identity = self._identity(lineage_id, key)
        with self.database.transaction() as connection:
            connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || %s,0))",
                               (":" + self.table + ":" + json.dumps(identity),))
            row = connection.execute(f"SELECT {self.payload} FROM {self.table} WHERE {self._where}", identity).fetchone()
            original = located_record(row[self.payload]) if row else {}
            state = deepcopy(original)
            yield state
            if state == original:
                return
            if self.table == "effect_work":
                path = state.get("trigger_path_id") or original.get("trigger_path_id")
                if path:
                    connection.execute(
                        "UPDATE trigger_path_work SET checkpoint_json=jsonb_set(checkpoint_json,'{revision}',"
                        "to_jsonb((checkpoint_json->>'revision')::bigint+1)) WHERE trigger_path_id=%s", (path,),
                    )
            if not state:
                connection.execute(f"DELETE FROM {self.table} WHERE {self._where}", identity)
                return
            columns = COLUMNS[self.table]
            conflict = "(coalesce(lineage_id,''))" if self.table == "lineage_human_notifications" else ','.join(columns[:-1])
            connection.execute(
                f"INSERT INTO {self.table}({','.join(columns)}) VALUES ({','.join('%s' for _ in columns)}) "
                f"ON CONFLICT({conflict}) DO UPDATE SET {self.payload}=excluded.{self.payload}",
                (*identity, json_text(state, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)),
            )


def repository(table):
    """Declare a fixed owner on LineageDataStore; no public namespace argument."""
    if table not in TABLES:
        raise ValueError(table)
    return cached_property(lambda store: WorkRepository(store.database, table))
