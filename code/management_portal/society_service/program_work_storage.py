"""Durable Program work, partitioned by the object which owns each fact.

A transaction reads and locks only the objects it touches: one Event Source,
one wire's queued deliveries, one component checkpoint, one delivery profile. Persistence
writes only changed rows. There is no serialized Program snapshot: pending
deliveries, source positions and component checkpoints have independent
identities. Terminal observations remain in Trigger Path steps. Component work retains checkpoints even after their component is removed.
"""
from __future__ import annotations

import json
import logging
from collections.abc import MutableMapping
from contextlib import contextmanager
from typing import Any, Callable, Iterable, Iterator

from management_common.terminal_status import TERMINAL_STATUS_SQL
from management_common.json_columns import json_text
from management_common.location_records import located_record


# Collection names are the evaluator's contract, not an open namespace API.
MAP_FIELDS = {"event_sources", "component_states", "delivery_profiles"}
COLUMNS = {"lineage_program_work": ("lineage_id", "collection", "key", "secondary", "position", "payload")}
RECOVERY_INDEXES = {
    "operator_pending_recovery_idx": "ON lineage_program_work(lineage_id) WHERE collection='component_states' "
                                     "AND COALESCE(payload->'pending_deliveries','{}'::jsonb)<>'{}'::jsonb",
}
# Objects are locked in this order (and by id within a collection) so that
# transactions touching several objects cannot deadlock.
LOCK_ORDER = ("event_sources", "event_wires", "expired_deliveries", "component_states", "delivery_profiles")
ITEM_FIELDS = ("event_sources", "event_wires", "component_states", "delivery_profiles")
LOGGER = logging.getLogger(__name__)


def release_held_relay_reads(connection):
    """Repair old holds where the first and only call was a busy request lookup.

    Keep the occurrence, call journal, instruction ID, and original caller.
    The dispatcher reclaims the same delivery using the normal recovery policy.
    """
    connection.execute("""
        UPDATE lineage_program_work w SET payload = w.payload - 'recovery_blocked'
          FROM effect_work e
         WHERE w.collection='event_wires'
           AND w.payload->'recovery_blocked'->>'instruction'='GetRelayContext'
           AND e.lineage_id=w.lineage_id
           AND e.activation_key=w.payload->'recovery_blocked'->>'activation_key'
           AND e.checkpoint_json->>'status'='running'
           AND e.checkpoint_json->>'source_wire_id'=w.key
           AND e.checkpoint_json->>'event_id'=w.payload->'event'->>'id'
           AND (e.checkpoint_json->'calls') - 'c1'='{}'::jsonb
           AND e.checkpoint_json->'calls'->'c1'->>'instruction_id'
               =w.payload->'recovery_blocked'->>'instruction_id'
           AND e.checkpoint_json->'calls'->'c1' @> '{"instruction":"GetRelayContext","status":"unresolved",
                 "error":{"code":"instruction.owner_unavailable","commit_state":"unknown","retryable":true,
                          "details":{"reason":"database.busy","receipt_unavailable":true}}}'::jsonb
    """)


def paused_source_wait_sql(prefix: str = "") -> str:
    """An intact route waiting only for its Event Source to open (wire alias w)."""
    return f"""(
        COALESCE(w.payload->>'expires_at','')='' AND NOT w.payload ? 'recovery_blocked'
        AND NOT w.payload ? 'dispatch_token'
        AND COALESCE(w.payload->'event'->'identity','{{}}'::jsonb) <> '{{}}'::jsonb
        AND EXISTS (
            SELECT FROM {prefix}lineage_program_work source
            JOIN {prefix}lineage_edges edge ON edge.lineage_id=source.lineage_id
                AND edge.source_node_id=source.key AND edge.edge_type='route'
            WHERE source.lineage_id=w.lineage_id AND source.collection='event_sources'
              AND source.key=w.payload->>'event_source_id' AND edge.edge_id=w.key
              AND source.payload->>'paused'='true'
        ))"""


def recovery_lineage_ids(connection: Any) -> set[str]:
    """Discover pending Program deliveries without opening idle definitions."""
    return {row["lineage_id"] for row in connection.execute(f"""
        SELECT w.lineage_id FROM lineage_program_work w WHERE w.collection='event_wires'
            AND NOT w.payload ? 'recovery_blocked' AND NOT {paused_source_wait_sql()}
        UNION SELECT lineage_id FROM lineage_program_work WHERE collection='expired_deliveries' AND NOT payload ? 'recovery_blocked'
        UNION SELECT lineage_id FROM lineage_program_work
            WHERE collection='component_states' AND COALESCE(payload->'pending_deliveries','{{}}'::jsonb)<>'{{}}'::jsonb
            AND EXISTS (SELECT 1 FROM jsonb_each(payload->'pending_deliveries') p
                        WHERE NOT p.value ? 'recovery_blocked')
    """).fetchall()}



def prune_delivery_profiles(connection: Any, *, lineage_id: str = "", message_id: str = "") -> int:
    """Delete only profiles whose input is durably terminal, including ordinary Events."""
    clauses = [
        "p.collection='delivery_profiles'",
        "EXISTS (SELECT 1 FROM conversation_input_states s WHERE s.message_id=p.key "
        f"AND s.state IN {TERMINAL_STATUS_SQL})",
        "NOT EXISTS (SELECT 1 FROM conversation_input_states s WHERE s.message_id=p.key "
        f"AND s.state NOT IN {TERMINAL_STATUS_SQL})",
    ]
    parameters = []
    if lineage_id:
        clauses.append("p.lineage_id=%s")
        parameters.append(lineage_id)
    if message_id:
        clauses.append("p.key=%s")
        parameters.append(message_id)
    return connection.execute(
        "DELETE FROM lineage_program_work p WHERE " + " AND ".join(clauses), tuple(parameters),
    ).rowcount


def encode(value: object) -> str:
    return json_text(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def create_schema(connection: Any) -> None:
    connection.execute("""CREATE TABLE lineage_program_work (
        lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        collection TEXT NOT NULL, key TEXT NOT NULL, secondary TEXT NOT NULL DEFAULT '',
        position INTEGER NOT NULL DEFAULT 0, payload JSONB NOT NULL,
        PRIMARY KEY(lineage_id,collection,key,secondary),
        CHECK (collection IN ('event_sources','component_states','delivery_profiles','event_wires','expired_deliveries')),
        CHECK (collection IN ('expired_deliveries','event_wires') OR (secondary='' AND position=0)))""")
    for name, definition in RECOVERY_INDEXES.items():
        connection.execute(f"CREATE INDEX {name} {definition}")


def read(connection: Any, lineage_id: str, *, collection: str = "", keys: list[str] | None = None) -> dict[str, Any]:
    """Read one snapshot. Restrict projections at the storage boundary."""
    result: dict[str, Any] = {}
    if keys == []:
        return result
    where = "lineage_id=%s"
    params: list[Any] = [lineage_id]
    if collection:
        where += " AND collection=%s"
        params.append(collection)
    if keys is not None:
        where += " AND key=ANY(%s)"
        params.append(keys)
    rows = connection.execute(
        f"SELECT collection,key,payload FROM lineage_program_work WHERE {where} "
        "ORDER BY collection,position,key,secondary", params,
    ).fetchall()
    for row in rows:
        field, key = row["collection"], row["key"]
        value = row["payload"]
        if field in MAP_FIELDS:
            result.setdefault(field, {})[key] = value
        elif field == "event_wires":
            result.setdefault(field, {}).setdefault(key, {"pending_events": []})["pending_events"].append(value)
        else:
            result.setdefault(field, []).append(value)
    return result


Rows = dict[tuple[str, ...], tuple[Any, ...]]


def read_object(connection: Any, lineage_id: str, field: str, key: str) -> Any:
    """One stored source, operator or delivery profile, without locking; None when absent."""
    row = connection.execute(
        "SELECT payload FROM lineage_program_work WHERE lineage_id=%s AND collection=%s AND key=%s AND secondary=''",
        (lineage_id, field, key),
    ).fetchone()
    return None if row is None else located_record(row["payload"])


def _item_rows(field: str, key: str, value: Any) -> Rows:
    """The rows one object is stored as; none when it is absent."""
    if value is None:
        return {}
    if field != "event_wires":
        return {(key, ""): (0, encode(value))}
    rows: Rows = {}
    for position, delivery in enumerate(value.get("pending_events") or []):
        identity = (key, delivery["claim_token"])
        if identity in rows:
            raise ValueError("Duplicate pending Event delivery identity")
        rows[identity] = (position, encode(delivery))
    return rows


def _expired_rows(notices: list[Any] | None) -> Rows:
    rows: Rows = {}
    for position, notice in enumerate(notices or []):
        identity = (notice["wire_id"], notice["cursor"])
        if identity in rows:
            raise ValueError("Duplicate expiry notice identity")
        rows[identity] = (position, encode(notice))
    return rows


def _write_rows(connection: Any, lineage_id: str, field: str, old: Rows, new: Rows) -> None:
    removed = old.keys() - new.keys()
    if removed:
        connection.executemany(
            "DELETE FROM lineage_program_work WHERE lineage_id=%s AND collection=%s AND key=%s AND secondary=%s",
            [(lineage_id, field, *key) for key in removed],
        )
    changed = [(lineage_id, field, *key, *value) for key, value in new.items() if old.get(key) != value]
    if changed:
        connection.executemany(
            "INSERT INTO lineage_program_work(lineage_id,collection,key,secondary,position,payload) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(lineage_id,collection,key,secondary) "
            "DO UPDATE SET position=excluded.position,payload=excluded.payload",
            changed,
        )
        if field in {"event_wires", "expired_deliveries"} or (field == "component_states" and any(
                json.loads(value[-1]).get("pending_deliveries") for value in changed)):
            from .background_tasks import schedule_program
            schedule_program(connection, lineage_id)


class _Objects(MutableMapping):
    """One collection of a Lineage's Program work; each object loads and locks on first use."""

    def __init__(self, work: "ProgramWork", field: str) -> None:
        self._work = work
        self.field = field
        self.data: dict[str, Any] = {}
        self.loaded: set[str] = set()
        self.complete = False

    def _key(self, key: Any) -> str:
        clean = str(key)
        if clean not in self.loaded:
            self._work._load(self.field, [clean])
        return clean

    def __getitem__(self, key: Any) -> Any:
        return self.data[self._key(key)]

    def __setitem__(self, key: Any, value: Any) -> None:
        self.data[self._key(key)] = value

    def __delitem__(self, key: Any) -> None:
        del self.data[self._key(key)]

    def __contains__(self, key: object) -> bool:
        return self._key(key) in self.data

    def __iter__(self) -> Iterator[str]:
        self._work._load_all(self.field)
        return iter(list(self.data))

    def __len__(self) -> int:
        self._work._load_all(self.field)
        return len(self.data)

    def __repr__(self) -> str:
        return f"<Program {self.field} of {self._work.lineage_id}: {sorted(self.loaded)} loaded>"


class ProgramWork(MutableMapping):
    """A Lineage's Program work inside one transaction.

    It reads like ``read()``'s mapping, but an object is read, and locked for
    the rest of the transaction, only when the transaction first touches it;
    iterating a collection loads all of its objects.  ``normalize(field, key,
    value)`` is applied to each object as it loads and before it is written;
    returning ``None`` removes it.  After the transaction ``changed`` tells
    whether any normalized object changed.
    """

    def __init__(self, connection: Any, lineage_id: str, normalize: Callable[[str, str, Any], Any] | None = None) -> None:
        self._connection = connection
        self.lineage_id = lineage_id
        self._normalize = normalize or (lambda _field, _key, value: value)
        self._objects = {field: _Objects(self, field) for field in ITEM_FIELDS}
        self._expired: list[Any] | None = None
        self._stored: dict[tuple[str, str], Rows] = {}
        self._signatures: dict[tuple[str, str], str | None] = {}
        self._held: tuple[int, str] = (-1, "")
        self.changed = False

    def _lock(self, field: str, keys: Iterable[str]) -> None:
        scopes = sorted(f"{self.lineage_id}:{field}:{key}" for key in keys)
        if not scopes:
            return
        rank = LOCK_ORDER.index(field)
        if (rank, scopes[0]) < self._held:
            LOGGER.warning(
                "Program work locked out of order: %s after %s", scopes[0], self._held[1], stack_info=True,
            )
        self._held = max(self._held, (rank, scopes[-1]))
        self._connection.execute(
            "SELECT count(pg_advisory_xact_lock(hashtextextended(current_schema() || ':program-work:' || scope, 0))) "
            "FROM (SELECT scope FROM unnest(%s::text[]) AS scope ORDER BY scope COLLATE \"C\") ordered",
            (scopes,),
        ).fetchone()

    def _load(self, field: str, keys: Iterable[str]) -> None:
        objects = self._objects[field]
        keys = sorted({key for key in keys if key not in objects.loaded})
        if not keys:
            return
        self._lock(field, keys)
        raw: dict[str, Any] = {}
        for row in self._connection.execute(
            "SELECT key,payload FROM lineage_program_work WHERE lineage_id=%s AND collection=%s "
            "AND key=ANY(%s) ORDER BY key,position,secondary", (self.lineage_id, field, keys),
        ).fetchall():
            value = located_record(row["payload"])
            if field == "event_wires":
                raw.setdefault(row["key"], {"pending_events": []})["pending_events"].append(value)
            else:
                raw[row["key"]] = value
        for key in keys:
            stored = raw.get(key)
            self._stored[(field, key)] = _item_rows(field, key, stored)
            value = None if stored is None else self._normalize(field, key, stored)
            self._signatures[(field, key)] = None if value is None else encode(value)
            objects.loaded.add(key)
            if value is not None:
                objects.data[key] = value

    def _load_all(self, field: str, also: Iterable[str] = ()) -> None:
        objects = self._objects[field]
        if objects.complete:
            self._load(field, also)
            return
        self._load(field, [*also, *(row["key"] for row in self._connection.execute(
            "SELECT DISTINCT key FROM lineage_program_work WHERE lineage_id=%s AND collection=%s", (self.lineage_id, field),
        ).fetchall())])
        objects.complete = True

    def _expired_deliveries(self) -> list[Any]:
        if self._expired is None:
            self._lock("expired_deliveries", [""])
            stored = [located_record(row["payload"]) for row in self._connection.execute(
                "SELECT payload FROM lineage_program_work WHERE lineage_id=%s AND collection='expired_deliveries' ORDER BY position,key,secondary",
                (self.lineage_id,),
            ).fetchall()]
            self._stored[("expired_deliveries", "")] = _expired_rows(stored)
            value = self._normalize("expired_deliveries", "", stored) if stored else []
            self._signatures[("expired_deliveries", "")] = encode(value)
            self._expired = value
        return self._expired

    def __getitem__(self, field: str) -> Any:
        if field == "expired_deliveries":
            return self._expired_deliveries()
        return self._objects[field]

    def __setitem__(self, field: str, value: Any) -> None:
        if field == "expired_deliveries":
            self._expired_deliveries()
            self._expired = list(value or [])
            return
        objects = self._objects[field]
        replacement = {str(key): item for key, item in dict(value or {}).items()}
        # Existing and new objects are locked together, in order.
        self._load_all(field, also=replacement)
        objects.data = replacement

    def __delitem__(self, field: str) -> None:
        raise TypeError("Program work collections cannot be removed")

    def __iter__(self) -> Iterator[str]:
        return iter(LOCK_ORDER)

    def __len__(self) -> int:
        return len(LOCK_ORDER)

    def flush(self) -> None:
        """Write the objects this transaction changed."""
        for field in ITEM_FIELDS:
            objects = self._objects[field]
            old: Rows = {}
            new: Rows = {}
            for key in sorted(objects.loaded):
                value = objects.data.get(key)
                value = None if value is None else self._normalize(field, key, value)
                if value is None:
                    objects.data.pop(key, None)
                else:
                    objects.data[key] = value
                rows = _item_rows(field, key, value)
                # Map rows already contain the normalized JSON. Wires store
                # each delivery separately, so retain their aggregate signature.
                signature = None
                if value is not None:
                    signature = rows[(key, "")][1] if field in MAP_FIELDS else encode(value)
                if signature != self._signatures[(field, key)]:
                    self.changed = True
                old.update(self._stored[(field, key)])
                new.update(rows)
            _write_rows(self._connection, self.lineage_id, field, old, new)
        if self._expired is not None:
            value = self._normalize("expired_deliveries", "", self._expired) if self._expired else []
            self._expired = value
            if encode(value) != self._signatures[("expired_deliveries", "")]:
                self.changed = True
            _write_rows(
                self._connection, self.lineage_id, "expired_deliveries",
                self._stored[("expired_deliveries", "")], _expired_rows(value),
            )


@contextmanager
def transaction(
    database: Any, lineage_id: str, *, normalize: Callable[[str, str, Any], Any] | None = None,
) -> Iterator[ProgramWork]:
    with database.transaction() as connection:
        work = ProgramWork(connection, lineage_id, normalize)
        yield work
        work.flush()
        if work.changed:
            connection.execute("SELECT pg_notify('tfi_changes', current_schema() || ':home_scheduled_runtime:' || %s)",
                               (lineage_id,))
