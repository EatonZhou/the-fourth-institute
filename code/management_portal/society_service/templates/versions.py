"""Append-only recipe revisions and their resolved, versioned edges."""
from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from psycopg.types.json import Jsonb

from management_common.canonical_json import canonical_json_digest
from .registry import TemplateError

CONTENT = ("kind", "category", "title", "description", "targets", "parameters", "body")
DDL = """
CREATE TABLE IF NOT EXISTS template_versions (
 template_id TEXT NOT NULL, version INTEGER NOT NULL, snapshot JSONB NOT NULL,
 content_hash TEXT NOT NULL, recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
 origin TEXT NOT NULL, PRIMARY KEY(template_id,version)
);
CREATE TABLE IF NOT EXISTS template_dependencies (
 template_id TEXT NOT NULL, template_version INTEGER NOT NULL, slot_key TEXT NOT NULL,
 dependency_id TEXT NOT NULL, dependency_version INTEGER,
 PRIMARY KEY(template_id,template_version,slot_key),
 FOREIGN KEY(template_id,template_version) REFERENCES template_versions,
 FOREIGN KEY(dependency_id,dependency_version) REFERENCES template_versions
);
CREATE INDEX IF NOT EXISTS template_dependencies_reverse
 ON template_dependencies(dependency_id,dependency_version);
CREATE TABLE IF NOT EXISTS template_store_versions (
 store_id TEXT NOT NULL, version INTEGER NOT NULL, snapshot JSONB NOT NULL,
 PRIMARY KEY(store_id,version)
);
CREATE INDEX IF NOT EXISTS templates_installed ON templates(created_by,installed_from_store_id);
"""


def references(template):
    # Each kind owns its slot names; storage only sees a graph of versioned IDs.
    from .kinds import get
    try:
        kind = get(template['kind'])
    except TemplateError:
        # Obsolete kinds may still have historical heads during schema installation.
        return {}
    references_for = getattr(kind, 'references', None)
    return references_for(template) if references_for else {}


def dependency_order(rows):
    """Write dependencies before their consumers, including during initial import."""
    batch = {row["template_id"]: row for row in rows}
    order = TopologicalSorter()
    for identity, row in batch.items():
        supplied = row.get("dependency_versions", {})
        order.add(identity)
        for slot, target in references(row).items():
            if target in batch and (slot not in supplied or supplied[slot] == batch[target]["version"]):
                order.add(identity, target)
    try:
        return [batch[key] for key in order.static_order()]
    except CycleError as exc:
        raise TemplateError("模板存在循环引用") from exc


def pins(c, identity, version):
    return {r["slot_key"]: r["dependency_version"] for r in c.execute(
        "SELECT slot_key,dependency_version FROM template_dependencies WHERE template_id=%s AND template_version=%s",
        (identity, version))}


def snapshot(c, identity, version):
    row = c.execute("SELECT snapshot FROM template_versions WHERE template_id=%s AND version=%s",
                    (identity, version)).fetchone()
    if not row:
        raise KeyError(f'{identity} v{version}')
    return {**row['snapshot'], 'dependency_versions': pins(c, identity, version)}


def resolve(c, template, *, legacy=False):
    result = {}
    supplied = template.get('dependency_versions', {})
    for slot, identity in references(template).items():
        if slot in supplied:
            version = supplied[slot]
        else:
            row = c.execute("SELECT version FROM templates WHERE template_id=%s", (identity,)).fetchone()
            version = row['version'] if row else None
        if version is None and not legacy:
            raise TemplateError(f'引用的模板缺失，请重新选择：{identity}')
        result[slot] = version
    return result


def recipe_hash(value, bound):
    content = {k: value[k] for k in CONTENT}
    if bound:
        content["dependencies"] = bound
    return canonical_json_digest(content)


def record(c, value, *, legacy=False):
    identity, version = value['template_id'], value['version']
    bound = resolve(c, value, legacy=legacy)
    payload = {k: v for k, v in value.items() if k != "dependency_versions"}
    digest = recipe_hash(value, bound)
    c.execute("INSERT INTO template_versions(template_id,version,snapshot,content_hash,origin) "
              "VALUES(%s,%s,%s,%s,%s)", (identity, version, Jsonb(payload), digest,
                                         'baseline' if legacy else 'saved'))
    for slot, target in references(value).items():
        c.execute("INSERT INTO template_dependencies VALUES(%s,%s,%s,%s,%s)",
                  (identity, version, slot, target, bound[slot]))
    value['dependency_versions'] = bound


def record_release(c, item):
    c.execute("INSERT INTO template_store_versions VALUES(%s,%s,%s)",
              (item["store_id"], item["version"], Jsonb({k:v for k,v in item.items() if k != "versions"})))


def backfill(c):
    """Import only observable heads, never manufacture missing historical content."""
    from management_common.database.time import decode_times
    missing = c.execute("SELECT t.* FROM templates t LEFT JOIN template_versions v USING(template_id,version) "
                        "WHERE v.template_id IS NULL")
    recipes = (decode_times(row, ("created_at", "updated_at")) for row in missing)
    for row in dependency_order(recipes):
        record(c, row, legacy=True)
    for row in c.execute("SELECT t.* FROM template_store_items t LEFT JOIN template_store_versions v "
                         "USING(store_id,version) WHERE v.store_id IS NULL"):
        item = decode_times(row, ('published_at','updated_at','unpublished_at'))
        item['dependency_versions'] = resolve(c, item, legacy=True)
        item['origin'] = 'baseline'
        record_release(c, item)
