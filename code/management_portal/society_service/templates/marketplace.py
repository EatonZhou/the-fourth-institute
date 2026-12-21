"""Published snapshots and atomic synchronization of personally owned copies."""

from contextlib import contextmanager
from copy import deepcopy
import secrets

from management_common.database.time import decode_times

from ..graph.script_candidate import require_publishable
from . import kinds, store, versions
from .persistence import STORE_FIELDS as FIELDS, STORE_TIMES as TIMES, store_items as items, write_store_items as _write
from .registry import TemplateError, now

INSTALL = ("installed_from_store_id", "installed_store_version", "installed_store_hash")


def group_for(template):
    if template['kind'] == 'structure' and any(r.get('from') == 'new' for r in template['body'].get('roles', [])):
        return 'organization'
    return {"structure": "duty", "familize": "organization", "role": "role"}.get(template["kind"], "task")


def instructions_used(template):
    from ..lineage.effect_script import parse

    kind, body = template["kind"], template["body"]
    if kind == "prompt":
        return ["DeliverMessage"]
    if kind == "familize":
        return ["Familize"]
    if kind == 'role':
        return ['Functionalize', 'ApplyLineageChanges']
    names = []
    for role in body.get("roles", []):
        if role["from"] == "new":
            names.append("CreateResident")
    if body.get("components") or body.get("wires"):
        names.append("ApplyLineageChanges")
    if body.get("function_block"):
        names.append("Functionalize")
    for component in body.get("components", []):
        script = component.get("config", {}).get("script")
        if script:
            names.extend(call.instruction for call in parse(script).calls)
    return list(dict.fromkeys(names))


def annotate(templates, records=None):
    if records is None:
        with store.database().read() as connection:
            records = items(connection)
    by_id = {item["store_id"]: item for item in records}
    by_source = {item["source_template_id"]: item for item in records}
    result = []
    for template in templates:
        source = by_id.get(template.get("installed_from_store_id"))
        published = by_source.get(template.get("template_id"))
        status = None
        if template.get("installed_from_store_id"):
            status = {"store_id": template["installed_from_store_id"],
                      "publisher": source["publisher"] if source else "",
                      "installed_version": template["installed_store_version"],
                      "latest_version": source["version"] if source else template["installed_store_version"],
                      "latest_release_note": source["release_note"] if source else "",
                      "store_active": bool(source and source["active"]),
                      "has_update": bool(source and source["active"] and source["version"] > template["installed_store_version"]),
                      "locally_modified": versions.recipe_hash(template, template.get("dependency_versions")) != template["installed_store_hash"]}
        result.append({**template, "store_status": status,
                       "published_store": {key: published[key] for key in ("store_id", "version", "active", "published_at")} if published else None})
    return result


def describe(template, *, editor_graph=True):
    kind = kinds.get(template["kind"])
    editor = kind.editor()
    if editor_graph and hasattr(kind, 'editor_graph'):
        editor = {**editor, 'graph': kind.editor_graph(template)}
    return {**template, "behavior": kind.describe(template), "editor": editor,
            "application_parameters": kinds.application_parameters(template)}


def get_template(template_id, version=None):
    annotated=annotate([store.get_persisted(template_id, version)])[0]
    try:
        value=describe(annotated)
    except TemplateError as error:
        if annotated['kind'] not in {'role','familize'}:
            raise
        value=describe(annotated,editor_graph=False)
        value['editor']['graph_error']=str(error)
    with store.database().read() as connection:
        history = [dict(r) for r in connection.execute(
            "SELECT version,content_hash,origin FROM template_versions WHERE template_id=%s AND version<=%s "
            "ORDER BY version DESC", (annotated['template_id'], annotated["version"]))]
    return {**value, 'referenced_by':store.references(annotated['template_id']), 'saved_versions':history}


def _installation_order(row):
    return (-row["installed_store_version"], row["category"], row["title"], row["template_id"])


def _store_inventory(connection, actor, records):
    templates = sorted(
        store.current_recipes(connection, actor),
        key=lambda row: (row["category"], row["title"], row["template_id"]),
    )
    annotated = annotate(templates, records)
    own = {row["template_id"]: row for row in annotated if row["created_by"] == actor}
    installed = {}
    for row in own.values():
        identity = row.get("installed_from_store_id")
        if identity and (identity not in installed or _installation_order(row) < _installation_order(installed[identity])):
            installed[identity] = row
    return own, installed


def _describe_item(item, actor, own, installed):
    from management_portal import permission_system
    from ..resident.record_domain import find_resident
    publisher = find_resident(item['publisher']) if item['publisher'].startswith('resident_') else None
    local = installed.get(item["store_id"])
    status = local["store_status"] if local else {}
    return {**describe(item), "group": group_for(item),
            'publisher_title': (publisher or {}).get('title') or ('Resident' if item['publisher'].startswith('resident_') else item['publisher']),
            "instructions_used": instructions_used(item), "is_publisher": item["publisher"] == actor,
            "can_unpublish": permission_system.allows(actor, "UnpublishTemplate", {"store_id": item["store_id"]}),
            "source_available": item["source_template_id"] in own,
            "installed_template_id": local["template_id"] if local else None,
            "installed_version": status.get("installed_version"),
            "has_update": status.get("has_update", False), "locally_modified": status.get("locally_modified", False)}


def listing(actor, *, search="", group=None):
    with store.database().read() as connection:
        records = items(connection)
        own, installed = _store_inventory(connection, actor, records)
    result = []
    for item in records:
        if not item["active"]:
            continue
        if group and group_for(item) != group:
            continue
        if search and search.casefold() not in " ".join(str(item[key]) for key in ("title", "description", "publisher")).casefold():
            continue
        result.append(_describe_item(item, actor, own, installed))
    return sorted(result, key=lambda item: (item["title"], item["store_id"]))


def get_item(store_id, actor, version=None):
    with store.database().read() as connection:
        row = connection.execute(
            "SELECT t.*, v.snapshot->'dependency_versions' AS dependency_versions FROM template_store_items t "
            "JOIN template_store_versions v USING(store_id,version) WHERE store_id=%s AND active", (store_id,)
        ).fetchone()
        if row is None:
            raise KeyError(store_id)
        item = decode_times(row, TIMES)
        if version is not None:
            saved = connection.execute("SELECT snapshot FROM template_store_versions WHERE store_id=%s AND version=%s",
                                       (store_id,version)).fetchone()
            if not saved:
                raise KeyError(f'{store_id} v{version}')
            item = {**saved["snapshot"], "versions":item["versions"], "active":True}
        own, installed = _store_inventory(connection, actor, [item])
    return _describe_item(item, actor, own, installed)


def publish(template_id, actor, release_note=""):
    with store.database().transaction("templates") as connection:
        template = connection.execute("SELECT * FROM templates WHERE template_id=%s",(template_id,)).fetchone()
        if template is None:
            raise KeyError(template_id)
        from .persistence import with_pins
        template = with_pins(connection, template)
        if template.get("builtin_key"):
            raise TemplateError("内置模板不能发布到商店")
        require_publishable(template)
        bound = template.get("dependency_versions", {})
        for key, identity in versions.references(template).items():
            require_publishable(versions.snapshot(connection, identity, bound[key]))
        creator = str(template.get("created_by") or "")
        previous = connection.execute("SELECT * FROM template_store_items WHERE source_template_id=%s",
                                      (template_id,)).fetchone()
        version = previous["version"] + 1 if previous else 1
        item = {key: deepcopy(template[key]) for key in store.CONTENT}
        stamp, digest = now(), versions.recipe_hash(item, bound)
        item.update(store_id=previous["store_id"] if previous else "store-" + secrets.token_hex(6),
                    source_template_id=template_id, publisher=previous["publisher"] if previous else creator,
                    version=version, release_note=release_note,
                    content_hash=digest, active=True, published_at=stamp, updated_at=stamp, unpublished_at=None,
                    versions=[*(previous["versions"] if previous else []),
                              {"version": version, "release_note": release_note, "content_hash": digest, "published_at": stamp}])
        item["dependency_versions"] = bound
        _write(connection, [item])
        versions.record_release(connection, {**item, "source_version":template["version"]})
        records = [item]
        own, installed = _store_inventory(connection, actor, records)
    return {"item": _describe_item(item, actor, own, installed),
            "template": describe(annotate([template], records)[0])}


@contextmanager
def _installation(store_id, actor, target=None):
    with store.database().transaction("templates") as connection:
        row = connection.execute(
            "SELECT t.*, v.snapshot->'dependency_versions' AS dependency_versions FROM template_store_items t "
            "JOIN template_store_versions v USING(store_id,version) WHERE store_id=%s AND active", (store_id,)).fetchone()
        if row is None:
            raise TemplateError("商店模板不存在或已下架")
        item = decode_times(row, TIMES)
        selected = connection.execute("SELECT * FROM templates WHERE template_id=%s", (target,)) if target else connection.execute(
            "SELECT * FROM templates WHERE created_by=%s AND installed_from_store_id=%s", (actor,store_id))
        from .persistence import with_pins
        rows = {row["template_id"]: with_pins(connection, row) for row in selected.fetchall()}
        yield connection, item, rows, [item]


def _matching_installation(item, rows, target_template_id):
    previous = rows.get(target_template_id)
    if previous is None or previous["installed_from_store_id"] != item["store_id"]:
        raise TemplateError("目标模板与商店条目不匹配")
    return previous


def _installed_snapshot(item, actor, *, previous=None):

    stamp = now()
    value = {key: deepcopy(item[key]) for key in store.CONTENT}
    value.update(
        dependency_versions=item["dependency_versions"],
        template_id=previous["template_id"] if previous else "template_" + secrets.token_hex(6),
        builtin_key=None, builtin_source=None,
        created_by=previous["created_by"] if previous else actor, created_at=previous["created_at"] if previous else stamp,
        updated_by=actor, updated_at=stamp, version=previous["version"] + 1 if previous else 1,
        installed_from_store_id=item["store_id"], installed_store_version=item["version"],
        installed_store_hash=versions.recipe_hash(value, item["dependency_versions"]),
    )
    return value


def install(store_id, actor):
    with _installation(store_id, actor) as (connection, item, rows, records):
        value = min((row for row in rows.values()
                     if row["created_by"] == actor and row["installed_from_store_id"] == store_id),
                    key=_installation_order, default=None)
        if value is None:
            value = _installed_snapshot(item, actor)
            store._write(connection, [value])
    return {"template": describe(annotate([value], records)[0])}


def update_installed(store_id, actor, *, target_template_id):
    with _installation(store_id, actor, target_template_id) as (connection, item, rows, records):
        previous = _matching_installation(item, rows, target_template_id)
        value = _installed_snapshot(item, actor, previous=previous)
        store._write(connection, [value])
    return {"template": describe(annotate([value], records)[0])}


def install_as_new(store_id, actor, *, target_template_id):
    with _installation(store_id, actor, target_template_id) as (connection, item, rows, records):
        previous = _matching_installation(item, rows, target_template_id)
        connection.execute("UPDATE templates SET installed_from_store_id=NULL,installed_store_version=NULL,"
                           "installed_store_hash=NULL WHERE template_id=%s", (target_template_id,))
        value = _installed_snapshot(item, actor)
        store._write(connection, [value])
    return {"template": describe(annotate([value], records)[0]), "detached_template_id": target_template_id}


def unpublish(store_id, actor):
    with store.database().transaction("templates") as connection:
        stamp = now()
        if not connection.execute("UPDATE template_store_items SET active=false, unpublished_at=%s, updated_at=%s "
                                  "WHERE store_id=%s RETURNING store_id", (stamp,stamp,store_id)).fetchone():
            raise KeyError(store_id)
    return {"store_id": store_id, "active": False}
