"""Convert the ID-based Family catalogue while the owner holds its publication lock."""

from collections import defaultdict
from copy import deepcopy

from psycopg.types.json import Jsonb

from psycopg import sql
from management_portal.society_service.templates.persistence import content_hash


def convert_body(row, catalogue):
    if row["kind"] not in ("role", "familize"):
        return None
    body = deepcopy(row["body"])
    if row["kind"] == "familize":
        if "duty_templates" not in body:
            return None
        refs = body.pop("duty_templates")
        holder = "organization"
    else:
        refs = body["duties"]
        holder = body["role_key"]
        if all(isinstance(entry, dict) for entry in refs):
            return None
    snapshots = body.pop("duty_snapshots", {})
    entries = []
    for identity in refs:
        source = snapshots.get(identity) or catalogue.get(identity)
        if not source:
            raise ValueError(f"无法解析职责 {identity}")
        structure = source["body"]
        owner = structure["organization"]
        if owner["holder"] != holder or any(d["key"] == owner["task"] for d in entries):
            raise ValueError(f"职责归属或顺序冲突 {identity}")
        entries.append(
            {
                "key": owner["task"],
                "title": source["title"],
                "parameters": deepcopy(source["parameters"]),
                "body": deepcopy(structure),
            }
        )
    body["duties"] = entries
    return body


def _installed_sources(connection, owners, retiring, society_schema):
    # The two schemas belong to Society's graph and template domains in the same
    # database. The validated schema name includes the isolated instance namespace.
    schema = sql.Identifier(society_schema).as_string()
    blocks = f'{schema}.function_blocks'
    duties = f'{schema}.function_block_duties'
    lineages = f'{schema}.lineages'
    elements = f'{schema}.function_block_elements'
    if not connection.execute("SELECT to_regclass(%s) AS rel", (duties,)).fetchone()["rel"]:
        return 0
    candidates = list(owners.keys() | retiring)
    predicate = "(b.template_id=ANY(%s) OR d.parameters->'source'->>'template_id'=ANY(%s))"
    affected = connection.execute(
        f"SELECT DISTINCT b.lineage_id FROM {blocks} b JOIN {duties} d USING(function_block_id) "
        f"WHERE {predicate} ORDER BY b.lineage_id",
        (candidates, candidates),
    ).fetchall()
    count = 0
    for item in affected:
        lineage = item["lineage_id"]
        connection.execute(
            f"SELECT lineage_id FROM {lineages} WHERE lineage_id=%s FOR NO KEY UPDATE", (lineage,)
        )
        rows = connection.execute(
            f"SELECT b.function_block_id, b.template_id, d.parameters, parent.template_id AS parent_template "
            f"FROM {blocks} b JOIN {duties} d USING(function_block_id) "
            f"LEFT JOIN {elements} e ON e.element_id=b.function_block_id "
            f"LEFT JOIN {blocks} parent ON parent.function_block_id=e.function_block_id "
            f"WHERE b.lineage_id=%s AND {predicate}",
            (lineage, candidates, candidates),
        ).fetchall()
        changed = False
        for row in rows:
            params = row["parameters"]
            old = (params.get("source") or {}).get("template_id") or row["template_id"]
            choices = owners.get(old, [])
            owner = next((x for x in choices if x["template_id"] == row["parent_template"]), None)
            if owner is None and old in retiring:
                builtin = [x for x in choices if x["builtin"]]
                if len(builtin) != 1:
                    raise ValueError(f"无法唯一确定已施加职责的来源 {row['function_block_id']}")
                owner = builtin[0]
            if owner is None:  # A separately installed personal template retains its own source.
                continue
            params = {
                **params,
                "source": {key: owner[key] for key in ("template_id", "version", "duty_key")},
                "short_title": owner["title"],
            }
            connection.execute(
                f"UPDATE {duties} SET parameters=%s WHERE function_block_id=%s",
                (Jsonb(params), row["function_block_id"]),
            )
            connection.execute(
                f"UPDATE {blocks} SET template_id=%s WHERE function_block_id=%s",
                (owner["template_id"], row["function_block_id"]),
            )
            changed = True
            count += 1
        if changed:
            connection.execute(f"UPDATE {lineages} SET revision=revision+1 WHERE lineage_id=%s", (lineage,))
    return count


def migrate(connection, *, society_schema):
    versioned = connection.execute(
        "SELECT to_regclass(current_schema() || '.template_versions') AS t"
    ).fetchone()["t"] is not None
    rows = {r["template_id"]: r for r in connection.execute("SELECT * FROM templates")}
    declarations = {
        r["template_id"]: r["declaration"]
        for r in connection.execute("SELECT * FROM builtin_template_sources")
    }
    retiring = {
        i
        for i, t in declarations.items()
        if (
            t["builtin_key"].startswith("family_duty_")
            or t["builtin_key"] in ("family_review", "expand_ideas", "expand_plans")
        )
    }
    owners = defaultdict(list)
    report = {"templates": [], "store_items": [], "removed": sorted(retiring), "installed_sources": 0}
    for row in rows.values():
        if row["kind"] in ("explore", "script") and row["template_id"] not in retiring:
            raise ValueError("存在需要人工迁移的自定义交办 " + row["template_id"])
        body = convert_body(row, rows)
        if body is None:
            continue
        identity = row["template_id"]
        original = declarations.get(identity)
        hash_after = row["builtin_source"]
        if original:
            canonical = convert_body(original, declarations) or original["body"]
            hash_after = content_hash({**original, "body": canonical})
        refs = row["body"].get("duty_templates", row["body"].get("duties", []))
        for ref, entry in zip(refs, body["duties"], strict=True):
            owners[ref].append(
                {
                    "template_id": identity,
                    "version": row["version"] + 1,
                    "duty_key": entry["key"],
                    "title": entry["title"],
                    "builtin": bool(row["builtin_key"]),
                }
            )
        installed_hash = row["installed_store_hash"]
        if installed_hash and installed_hash == content_hash(row):
            installed_hash = content_hash({**row, "body": body})
        connection.execute(
            "UPDATE templates SET body=%s,version=version+1,builtin_source=%s,"
            "installed_store_hash=%s WHERE template_id=%s",
            (Jsonb(body), hash_after, installed_hash, identity),
        )
        report["templates"].append(identity)
    for identity in retiring - owners.keys():
        declaration = declarations[identity]
        if declaration["kind"] == "explore":
            continue
        if declaration["builtin_key"] != "family_duty_role_intake_assurance":
            raise ValueError(f"待撤下的职责没有持有模板 {identity}")
        current = rows.get(identity)
        if current and content_hash(current) != content_hash(declaration):
            raise ValueError(f"已撤下的接单保障职责存在本地修改 {identity}")
    for row in connection.execute("SELECT * FROM template_store_items").fetchall():
        if row["kind"] in ("script", "explore") or row["source_template_id"] in retiring:
            raise ValueError("存在需要人工迁移的商店快照 " + row["store_id"])
        body = convert_body(row, rows)
        if body is None:
            continue
        # A previously archived release keeps its original body and digest.
        # Convert the current listing as a new revision, retaining its active flag.
        if versioned and connection.execute(
            "SELECT 1 FROM template_store_versions WHERE store_id=%s AND version=%s",
            (row["store_id"], row["version"]),
        ).fetchone():
            from management_common.database.time import decode_times
            from management_portal.society_service.templates import persistence, versions as history
            from management_portal.society_service.templates.registry import now

            item = decode_times(row, persistence.STORE_TIMES)
            stamp = now()
            item.update(body=body, version=item["version"] + 1, release_note="内嵌职责定义",
                        published_at=stamp, updated_at=stamp)
            item["dependency_versions"] = history.resolve(connection, item, legacy=True)
            persistence.save_release(connection, item, origin="migration")
            report["store_items"].append(row["store_id"])
            continue
        digest = content_hash({**row, "body": body})
        versions = [
            {**v, "content_hash": digest} if v["version"] == row["version"] else v for v in row["versions"]
        ]
        connection.execute(
            "UPDATE template_store_items SET body=%s,content_hash=%s,versions=%s WHERE store_id=%s",
            (Jsonb(body), digest, Jsonb(versions), row["store_id"]),
        )
        connection.execute(
            "UPDATE templates SET installed_store_hash=%s WHERE installed_from_store_id=%s "
            "AND installed_store_version=%s AND installed_store_hash=%s",
            (digest, row["store_id"], row["version"], row["content_hash"]),
        )
        report["store_items"].append(row["store_id"])
    if retiring or owners:
        report["installed_sources"] = _installed_sources(connection, owners, retiring, society_schema)
    if retiring:
        ids = (list(retiring),)
        connection.execute("DELETE FROM templates WHERE template_id=ANY(%s)", ids)
        connection.execute("DELETE FROM builtin_template_sources WHERE template_id=ANY(%s)", ids)
    for identity, original in declarations.items():
        if identity in retiring:
            continue
        body = convert_body(original, declarations)
        if body is not None:
            updated = {**original, "body": body}
            connection.execute("UPDATE builtin_template_sources SET declaration=%s,content_hash=%s WHERE template_id=%s",
                               (Jsonb(updated), content_hash(updated), identity))
    if versioned and (report["templates"] or report["store_items"]):
        from management_portal.society_service.templates.versions import backfill
        backfill(connection)
    return report
