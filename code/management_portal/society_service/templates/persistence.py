"""The rows of the templates domain: its database, content identity and published snapshots."""

from __future__ import annotations
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration

from functools import lru_cache
from psycopg.types.json import Jsonb
from . import versions

from management_common.domain_database import DomainDatabase
from management_common.relational_rows import read_rows as sql_rows
from management_common.database.time import encode_times, decode_times


def read_rows(connection, table):
    return [decode_times(row, ('created_at', 'updated_at', 'installed_at')) for row in sql_rows(connection, table)]

CONTENT = versions.CONTENT
FIELDS = (
    *CONTENT,
    "installed_from_store_id",
    "installed_store_version",
    "installed_store_hash",
    "builtin_key",
    "builtin_source",
    "version",
    "created_at",
    "created_by",
    "updated_at",
    "updated_by",
)
STORE_TIMES = ("published_at", "updated_at", "unpublished_at")
STORE_FIELDS = ("source_template_id", "publisher", "version", "release_note", *CONTENT,
                "content_hash", "versions", "active", *STORE_TIMES)
DDL = """
CREATE TABLE IF NOT EXISTS templates (
 template_id TEXT PRIMARY KEY, kind TEXT NOT NULL, category TEXT NOT NULL,
 title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', targets JSONB NOT NULL,
 parameters JSONB NOT NULL, body JSONB NOT NULL, builtin_key TEXT, builtin_source TEXT,
 installed_from_store_id TEXT, installed_store_version INTEGER, installed_store_hash TEXT,
 version INTEGER NOT NULL, created_at TIMESTAMPTZ, created_by TEXT, updated_at TIMESTAMPTZ, updated_by TEXT
);
CREATE TABLE IF NOT EXISTS builtin_template_sources (
 builtin_key TEXT PRIMARY KEY, template_id TEXT NOT NULL UNIQUE,
 installed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP, declaration JSONB NOT NULL, content_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS template_id_redirects (old_id TEXT PRIMARY KEY, template_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS template_store_items (
 store_id TEXT PRIMARY KEY, source_template_id TEXT NOT NULL UNIQUE, publisher TEXT NOT NULL,
 version INTEGER NOT NULL, release_note TEXT NOT NULL DEFAULT '',
 kind TEXT NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
 targets JSONB NOT NULL, parameters JSONB NOT NULL, body JSONB NOT NULL,
 content_hash TEXT NOT NULL, versions JSONB NOT NULL DEFAULT '[]'::jsonb,
 active BOOLEAN NOT NULL DEFAULT TRUE, published_at TIMESTAMPTZ NOT NULL,
 updated_at TIMESTAMPTZ NOT NULL, unpublished_at TIMESTAMPTZ
);
"""


class TemplateDatabase(DomainDatabase):
    def install(self):
        with self.database.install_schema() as c:
            c.executescript(self.ddl)
            versions.backfill(c)


@lru_cache(maxsize=8)
def _database(dsn, namespace):
    return TemplateDatabase("templates", "templates", DDL + versions.DDL)


def database():
    return _database(
        portal_database_url(), configuration().database_namespace
    )


def content_hash(template):
    return versions.recipe_hash(template, {})


def upsert(c, table, key, fields, row, times):
    columns = (key, *fields)
    encoded = encode_times(row, times)
    values = [Jsonb(encoded[k]) if k in ('targets','parameters','body','versions') else encoded.get(k)
              for k in columns]
    c.execute(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join(['%s']*len(columns))}) "
              f"ON CONFLICT ({key}) DO UPDATE SET " + ','.join(f"{k}=excluded.{k}" for k in fields), values)


def write_rows(connection, rows):
    # Resolve dependencies only after every child in this batch exists.
    for row in versions.dependency_order(rows):
        upsert(connection, 'templates', 'template_id', FIELDS, row, ('created_at','updated_at'))
        versions.record(connection, row)


_STORE_QUERY = """
    SELECT t.*, v.snapshot->'dependency_versions' AS dependency_versions
      FROM template_store_items t JOIN template_store_versions v USING(store_id, version)
"""


def store_items(connection):
    return [decode_times(row, STORE_TIMES) for row in connection.execute(_STORE_QUERY)]


def active_item(connection, store_id):
    row = connection.execute(_STORE_QUERY + " WHERE store_id=%s AND active", (store_id,)).fetchone()
    return decode_times(row, STORE_TIMES) if row else None


def save_release(connection, item, *, source_version=None, origin="published"):
    """Append the same recipe to the public listing and the immutable archive."""
    value = dict(item)
    value["content_hash"] = versions.recipe_hash(value, value["dependency_versions"])
    summary = {key: value[key] for key in ("version", "release_note", "content_hash", "published_at")}
    value["versions"] = [*value.get("versions", []), summary]
    upsert(connection, "template_store_items", "store_id", STORE_FIELDS, value, STORE_TIMES)
    versions.record_release(connection, {**value, "source_version": source_version, "origin": origin})
    return value


def resolve_id(connection, identity):
    row = connection.execute('SELECT template_id FROM template_id_redirects WHERE old_id=%s', (identity,)).fetchone()
    return row['template_id'] if row else identity


def get_persisted(template_id, version=None):
    """Read the installed recipe without refreshing or installing builtins."""
    with database().read() as connection:
        template_id = resolve_id(connection, template_id)
        row = connection.execute(
            "SELECT * FROM templates WHERE template_id=%s", (template_id,)
        ).fetchone()
        if row is None:
            raise KeyError(template_id)
        if version is not None:
            return versions.snapshot(connection, template_id, version)
        return with_pins(connection, row)


def current_recipes(connection, actor=None):
    # Use one snapshot for both the catalogue and the dependency set of each head.
    query = """
        SELECT t.*, COALESCE((
            SELECT jsonb_object_agg(d.slot_key, d.dependency_version)
              FROM template_dependencies d
             WHERE d.template_id=t.template_id AND d.template_version=t.version
        ), '{}'::jsonb) AS dependency_versions
        FROM templates t
    """
    if actor is not None:
        query += " WHERE t.created_by=%s"
    return [decode_times(row, ("created_at", "updated_at"))
            for row in connection.execute(query, (actor,) if actor is not None else ())]


def with_pins(connection, row):
    item = decode_times(row, ('created_at','updated_at'))
    if versions.references(item):
        item["dependency_versions"] = versions.pins(connection, item["template_id"], item["version"])
    return item


def get_dependency(identity, version):
    # A removed catalogue entry still has immutable revisions referenced by other recipes.
    with database().read() as c:
        return versions.snapshot(c, identity, version)
