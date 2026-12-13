"""Personal preferences, bookmarks and UI associations; no access grants."""
from __future__ import annotations
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

from management_common.canonical_json import canonical_json

import copy
import hashlib
import re
from contextlib import contextmanager
from typing import Any, Iterator, Mapping

from management_common.database.time import iso_time
from management_common.clock import utc_now_iso


import json
from functools import lru_cache

from management_common.domain_database import DomainDatabase
from management_common.state import deletions


DDL = """
CREATE TABLE IF NOT EXISTS favorites (
    actor TEXT NOT NULL, surface TEXT NOT NULL, target_id TEXT NOT NULL,
    position BIGINT NOT NULL, PRIMARY KEY(actor,surface,target_id)
);
CREATE TABLE IF NOT EXISTS associations (
    actor TEXT NOT NULL, namespace TEXT NOT NULL, association_key TEXT NOT NULL,
    value_json JSONB NOT NULL, updated_at TIMESTAMPTZ,
    PRIMARY KEY(actor,namespace,association_key)
);
CREATE INDEX IF NOT EXISTS associations_namespace ON associations(namespace,actor);
"""


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return DomainDatabase('portal_ui', 'presentation', DDL)


def database():
    return _database(portal_database_url(), configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()


def preferences(actor):
    with database().read() as connection:
        row = connection.execute("SELECT value_json FROM associations WHERE actor=%s AND namespace='portal.preferences' AND association_key='current'", (actor,)).fetchone()
        return row[0] if row else {}


def update_preferences(actor, update):
    with database().transaction('preferences:' + actor) as connection:
        row = connection.execute("SELECT value_json FROM associations WHERE actor=%s AND namespace='portal.preferences' AND association_key='current'", (actor,)).fetchone()
        value = update(row[0] if row else {})
        connection.execute("""INSERT INTO associations (actor,namespace,association_key,value_json)
            VALUES (%s,'portal.preferences','current',%s::jsonb) ON CONFLICT(actor,namespace,association_key)
            DO UPDATE SET value_json=excluded.value_json""", (actor, json.dumps(value)))
        return value


def delete_preferences(actor):
    with database().transaction('preferences:' + actor) as connection:
        return bool(connection.execute("DELETE FROM associations WHERE actor=%s AND namespace='portal.preferences' AND association_key='current'", (actor,)).rowcount)


# Match the entire bookmark suffix and exact type, including legacy targets.
# The Web presentation:* cleanup owns physical removal after deletion commits.
def _deleted_navigation():
    return f"""EXISTS (
        SELECT 1 FROM {deletions.table()} d
        WHERE d.kind IN ('project','lineage') AND d.kind=split_part(f.target_id,':',1)
          AND d.resource_id=substr(f.target_id, strpos(f.target_id,':') + 1)
    )"""


def _favorite_ids(connection, actor, surface):
    visible = f" AND NOT {_deleted_navigation()}" if surface == 'lineage' else ""
    rows = connection.execute(
        f"SELECT target_id FROM favorites f WHERE actor=%s AND surface=%s{visible} ORDER BY position,target_id",
        (actor, surface),
    )
    return [row[0] for row in rows]


def favorite_groups(actor, surfaces):
    """Fetch only the requested collections in one snapshot, preserving order within each."""
    groups = {surface: [] for surface in surfaces}
    if groups:
        with database().read() as connection:
            for surface, target in connection.execute(
                'SELECT surface,target_id FROM favorites f WHERE actor=%s AND surface=ANY(%s) '
                f"AND (f.surface <> 'lineage' OR NOT {_deleted_navigation()}) "
                'ORDER BY surface,position,target_id', (actor, list(groups))
            ):
                groups[surface].append(target)
    return groups


def favorite_surfaces(connection, actor, target):
    return {row[0] for row in connection.execute(
        'SELECT surface FROM favorites WHERE actor=%s AND target_id=%s', (actor, target),
    )}


def favorite_ids(actor, surface):
    with database().read() as connection:
        return _favorite_ids(connection, actor, surface)


def repair_deleted_navigation_favorites(*, limit=500):
    """Maintenance only. Repeat until zero to drain legacy rows with verified markers."""
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be positive")
    with database().transaction() as connection:
        return connection.execute(f"""
            DELETE FROM favorites WHERE ctid IN (
                SELECT f.ctid FROM favorites f
                 WHERE f.surface='lineage' AND {_deleted_navigation()}
                 ORDER BY actor,target_id LIMIT %s FOR UPDATE
            )
        """, (limit,)).rowcount


def set_favorite(actor, surface, target, favorite, *, return_ids=True):
    with database().transaction('favorites:' + actor + ':' + surface) as connection:
        write_favorite(connection, actor, surface, target, favorite)
        if return_ids:
            return _favorite_ids(connection, actor, surface)


def write_favorite(connection, actor, surface, target, favorite):
    if favorite:
        if surface == 'lineage':
            kind, _, identifier = target.partition(':')
            if kind in {'project', 'lineage'}:
                # Serialize against deletion and reuse so a late insert cannot
                # survive an already completed presentation cleanup.
                deletions.lock_identity(connection, identifier)
                if deletions.get(connection, kind, identifier):
                    raise KeyError(identifier)
        connection.execute('''INSERT INTO favorites(actor,surface,target_id,position)
            SELECT %s,%s,%s,COALESCE(MAX(position),-1)+1 FROM favorites WHERE actor=%s AND surface=%s
            ON CONFLICT(actor,surface,target_id) DO NOTHING''', (actor, surface, target, actor, surface))
    else:
        connection.execute('DELETE FROM favorites WHERE actor=%s AND surface=%s AND target_id=%s', (actor, surface, target))


def forget_favorite_target(surface, target):
    """Remove a deleted object from everyone's favorites."""
    with database().transaction('favorites-target:' + surface + ':' + target) as connection:
        return connection.execute('DELETE FROM favorites WHERE surface=%s AND target_id=%s', (surface, target)).rowcount


def delete_actor_favorites(actor):
    """A deleted User's favorites on every surface."""
    with database().transaction('favorites:' + actor) as connection:
        return bool(connection.execute('DELETE FROM favorites WHERE actor=%s', (actor,)).rowcount)


def delete_actor_associations(actor):
    """Remove personal UI associations, including PDF highlights, on account deletion."""
    with database().transaction('associations:' + actor) as connection:
        return bool(connection.execute('DELETE FROM associations WHERE actor=%s', (actor,)).rowcount)


_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,159}$")
_MAX_KEY_CHARS = 600
_MAX_VALUE_BYTES = 1024 * 1024
_MAX_ASSOCIATIONS_PER_NAMESPACE = 2_000


def _name(value: object, field: str) -> str:
    normalized = str(value or "").strip()
    if not _NAME_RE.fullmatch(normalized):
        raise ValueError(f"{field} is invalid")
    return normalized


def _actor(value: object) -> str:
    normalized = str(value or "").strip()
    if (
        not normalized
        or len(normalized) > 160
        or any(ord(character) < 32 for character in normalized)
    ):
        raise ValueError("actor is invalid")
    return normalized


def _key(value: object) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > _MAX_KEY_CHARS:
        raise ValueError("key is required and must be at most 600 characters")
    return normalized


def _value(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("value must be an object")
    normalized = copy.deepcopy(dict(value))
    encoded = canonical_json(normalized).encode("utf-8")
    if len(encoded) > _MAX_VALUE_BYTES:
        raise ValueError(
            f"value is too large: {len(encoded)} bytes (maximum {_MAX_VALUE_BYTES} bytes)"
        )
    return normalized


class PortalUIStateStore:
    """Cross-device, actor-scoped associations owned by Portal presentation."""

    def __init__(self) -> None:
        self.database = database()

    def list(self, actor: object, namespace: object) -> list[dict[str, Any]]:
        with self.database.read() as connection:
            return [{"key": row[0], "value": row[1], "updated_at": iso_time(row[2])} for row in connection.execute(
                "SELECT association_key,value_json,updated_at FROM associations WHERE actor=%s AND namespace=%s ORDER BY association_key",
                (_actor(actor), _name(namespace, "namespace")))]

    def values_for_actors(self, actors, namespaces, key):
        with self.database.read() as connection:
            return {(row[0], row[1]): row[2] for row in connection.execute(
                "SELECT actor,namespace,value_json FROM associations WHERE actor=ANY(%s) "
                "AND namespace=ANY(%s) AND association_key=%s",
                (list(actors), list(namespaces), _key(key)))}

    def list_namespace(self, namespace: object) -> list[dict[str, Any]]:
        with self.database.read() as connection:
            return [{"actor": row[0], "key": row[1], "value": row[2]} for row in connection.execute(
                "SELECT actor,association_key,value_json FROM associations WHERE namespace=%s ORDER BY actor,association_key",
                (_name(namespace, "namespace"),))]

    def get(self, actor: object, namespace: object, key: object) -> dict[str, Any] | None:
        with self.database.read() as connection:
            row = connection.execute(
                "SELECT value_json,updated_at FROM associations WHERE actor=%s AND namespace=%s AND association_key=%s",
                (_actor(actor), _name(namespace, "namespace"), _key(key))).fetchone()
            return {"key": _key(key), "value": row[0], "updated_at": iso_time(row[1])} if row else None

    def put(self, actor: object, namespace: object, key: object, value: object) -> dict[str, Any]:
        actor_id, namespace_id, target = _actor(actor), _name(namespace, "namespace"), _key(key)
        normalized = _value(value)
        updated = utc_now_iso()
        with self.database.transaction("associations:" + actor_id + ":" + namespace_id) as connection:
            count = connection.execute("SELECT count(*) FROM associations WHERE actor=%s AND namespace=%s",
                                       (actor_id, namespace_id)).fetchone()[0]
            exists = connection.execute("SELECT 1 FROM associations WHERE actor=%s AND namespace=%s AND association_key=%s",
                                        (actor_id, namespace_id, target)).fetchone()
            if not exists and count >= _MAX_ASSOCIATIONS_PER_NAMESPACE:
                raise ValueError("namespace contains too many associations")
            connection.execute("""INSERT INTO associations VALUES (%s,%s,%s,%s::jsonb,%s)
                ON CONFLICT(actor,namespace,association_key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at""",
                (actor_id, namespace_id, target, json.dumps(normalized), updated))
        return {"key": target, "value": normalized, "updated_at": updated}

    def remove(self, actor: object, namespace: object, key: object) -> bool:
        actor_id, namespace_id, target = _actor(actor), _name(namespace, "namespace"), _key(key)
        with self.database.transaction("associations:" + actor_id + ":" + namespace_id) as connection:
            return bool(connection.execute("DELETE FROM associations WHERE actor=%s AND namespace=%s AND association_key=%s",
                                           (actor_id, namespace_id, target)).rowcount)

    @contextmanager
    def association_lock(
        self,
        actor: object,
        namespace: object,
        key: object,
    ) -> Iterator[None]:
        identity = "\0".join(
            (_actor(actor), _name(namespace, "namespace"), _key(key))
        )
        lock = hashlib.sha256(f"{self.database.database.schema}:ui-association:{identity}".encode()).digest()
        with self.database.database.advisory_lock(int.from_bytes(lock[:8], "big", signed=True)):
            yield


_STORE: PortalUIStateStore | None = None


def get_portal_ui_state_store() -> PortalUIStateStore:
    global _STORE
    if _STORE is None:
        _STORE = PortalUIStateStore()
    return _STORE



def require_mutable_namespace(namespace):
    if str(namespace or '').strip() == 'paper.conversations':
        raise PermissionError('Paper conversation references are managed by Paper')


def write_association(connection, actor, namespace, key, value, *, mode="upsert", wall_clock=False):
    """Owner write in the caller's transaction with explicit conflict semantics."""
    stamp = "clock_timestamp()" if wall_clock else "now()"
    args = (actor, namespace, key, json.dumps(value))
    if mode == "update":
        return connection.execute(f"""UPDATE associations SET value_json=%s::jsonb, updated_at={stamp}
            WHERE actor=%s AND namespace=%s AND association_key=%s""", (args[3], *args[:3])).rowcount
    if mode not in ("upsert", "create"):
        raise ValueError(f"Unknown association write mode {mode}")
    conflict = ("DO NOTHING" if mode == "create" else
                "DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at")
    return connection.execute(f"""INSERT INTO associations(actor,namespace,association_key,value_json,updated_at)
        VALUES (%s,%s,%s,%s::jsonb,{stamp}) ON CONFLICT(actor,namespace,association_key) {conflict}""", args).rowcount


def remove_association(connection, actor, namespace, key):
    return connection.execute("DELETE FROM associations WHERE actor=%s AND namespace=%s AND association_key=%s",
                              (actor, namespace, key)).rowcount


def touch_association(connection, actor, namespace, key):
    return connection.execute("""INSERT INTO associations(actor,namespace,association_key,value_json,updated_at)
        VALUES (%s,%s,%s,'{}',clock_timestamp())
        ON CONFLICT(actor,namespace,association_key) DO UPDATE
        SET updated_at=GREATEST(associations.updated_at,clock_timestamp())
        RETURNING updated_at""", (actor, namespace, key)).fetchone()[0]


def association_value(connection, actor, namespace, key):
    row = connection.execute("SELECT value_json FROM associations WHERE actor=%s AND namespace=%s "
                             "AND association_key=%s", (actor, namespace, key)).fetchone()
    return row[0] if row else None


def association_keys(connection, actor, namespace):
    return [row[0] for row in connection.execute(
        "SELECT association_key FROM associations WHERE actor=%s AND namespace=%s ORDER BY association_key",
        (actor, namespace))]


def association_items(connection, actor, namespace, *, prefix=None):
    condition = ""
    args = [actor, namespace]
    if prefix is not None:
        condition = " AND starts_with(association_key,%s)"
        args.append(prefix)
    return connection.execute("SELECT association_key,value_json FROM associations WHERE actor=%s AND namespace=%s"
                              + condition + " ORDER BY association_key", args).fetchall()


def recent_associations(connection, actor, namespace, after, limit, *, favorite_surface):
    condition = " AND (a.updated_at,a.association_key)<(%s::timestamptz,%s)" if after else ""
    return connection.execute(
        "SELECT a.association_key,a.updated_at,EXISTS (SELECT 1 FROM favorites f "
        "WHERE f.actor=a.actor AND f.surface=%s AND f.target_id=a.association_key) AS favorite "
        "FROM associations a WHERE a.actor=%s AND a.namespace=%s"
        + condition + " ORDER BY a.updated_at DESC,a.association_key DESC LIMIT %s",
        (favorite_surface, actor, namespace, *(after or ()), limit),
    ).fetchall()
