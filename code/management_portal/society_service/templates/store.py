"""The templates domain and its one-time builtin installation ledger."""

from __future__ import annotations

import secrets
from copy import deepcopy

from ..graph.script_candidate import reconcile, template_items
from .persistence import (  # noqa: F401  (the rows of the templates domain are read and written through this module)
    CONTENT, DDL, FIELDS, content_hash, current_recipes, database, get_persisted, read_rows, resolve_id, store_items,
    write_rows as _write, write_store_items,
)
from .registry import now, TemplateError
from . import versions
from .persistence import with_pins


def install_builtins(declarations):
    """Install publisher-supplied recipes, their restore sources and ledger atomically.

    Schema installation belongs to ``persistence.database().install()``. The
    publisher evaluates declarations in its verified source interpreter; reads
    and service startup never import definitions from the running checkout.
    """
    from psycopg.types.json import Jsonb
    from .kinds import normalize
    from .registry import TemplateError
    from management_common.resource.identity import get_resource_type_registry

    sources = {}
    identities = set()
    for raw in declarations:
        template = normalize(raw)
        key, template_id = template.get("builtin_key"), template.get("template_id")
        if not isinstance(key, str) or not key or key in sources or template_id in identities:
            raise TemplateError("内置模板声明需要唯一的 builtin_key 和 template_id")
        get_resource_type_registry().validate(template_id, "template")
        sources[key] = {**{field: template[field] for field in CONTENT},
                        "builtin_key": key, "template_id": template_id}
        identities.add(template_id)

    with database().transaction("templates") as connection:
        rows = {row["template_id"]: row for row in read_rows(connection, "templates")}
        published = {row["builtin_key"]: row for row in read_rows(connection, "builtin_template_sources")}
        published_ids = {row["template_id"]: key for key, row in published.items()}
        existing_ids = {row["builtin_key"]: row["template_id"] for row in rows.values() if row["builtin_key"]}
        changed = []
        for key, template in sources.items():
            template_id = template["template_id"]
            previous = rows.get(template_id)
            if (key in published and published[key]["template_id"] != template_id
                    or template_id in published_ids and published_ids[template_id] != key
                    or key in existing_ids and existing_ids[key] != template_id
                    or previous is not None and previous["builtin_key"] != key):
                raise TemplateError("内置模板的键与身份不能改变或覆盖其他模板")
            source = content_hash(template)
            connection.execute(
                "INSERT INTO builtin_template_sources(builtin_key,template_id,declaration,content_hash) "
                "VALUES (%s,%s,%s,%s) ON CONFLICT (builtin_key) DO UPDATE SET "
                "installed_at=coalesce(builtin_template_sources.installed_at,excluded.installed_at), declaration=excluded.declaration,content_hash=excluded.content_hash "
                "WHERE builtin_template_sources.installed_at IS NULL OR builtin_template_sources.declaration IS DISTINCT FROM excluded.declaration",
                (key, template_id, Jsonb(template), source),
            )
            if published.get(key, {}).get('installed_at') and previous is None:
                continue
            if previous is not None and (
                previous["builtin_source"] != content_hash(previous)
                or previous["builtin_source"] == source
            ):
                continue
            rows[template_id] = {
                **template,
                "builtin_source": source,
                "version": int(previous["version"]) + 1 if previous else 1,
                "created_at": previous["created_at"] if previous else now(),
                "created_by": previous["created_by"] if previous else "portal",
                "updated_at": now(),
                "updated_by": "portal",
            }
            changed.append(rows[template_id])
        _write(connection, changed)
    return {key: template["template_id"] for key, template in sources.items()}


def all_templates():
    with database().read() as connection:
        return sorted(
            current_recipes(connection),
            key=lambda row: (row["category"], row["title"], row["template_id"]),
        )


def get(template_id):
    return get_persisted(template_id)


def save(template, actor, *, template_id=None, transform=None, reviewed_effect_id=None, base_version=None):
    with database().transaction("templates", shared=True) as connection:
        previous = None
        rows = {}
        if template_id:
            template_id = resolve_id(connection, template_id)
            row = connection.execute("SELECT * FROM templates WHERE template_id=%s FOR UPDATE", (template_id,)).fetchone()
            if not row:
                raise KeyError(template_id)
            previous = with_pins(connection, row)
            if base_version is not None and str(previous["version"]) != str(base_version):
                from management_portal.hatg.contracts import InstructionError
                raise InstructionError('instruction.version_conflict', '模板已变化，请刷新后重试')
        if transform:
            template = transform(deepcopy(previous))
        reconcile(
            template_items(template), template_items(previous), actor,
            key='key', reviewed_effect_id=reviewed_effect_id,
        )
        if template['kind'] == 'familize' and template['body'].get('role_templates'):
            from .family_duty_sources import validate_composition
            from .role_recipes import resolve
            body = template['body']
            bound = versions.resolve(connection, template)
            template['dependency_versions'] = bound
            dependencies = {identity: versions.snapshot(connection, identity, bound[key])
                            for key, identity in body['role_templates'].items()}
            sources = resolve(body['role_templates'], body.get('role_duty_orders'), lookup=dependencies.__getitem__)
            validate_composition(sources, body.get('duties', []))
        if template['kind'] == 'familize' and template['body'].get('role_duty_orders'):
            body = template['body']
            orders = body.pop('role_duty_orders')
            for key in orders:
                previous_role = dependencies[sources[key]['template_id']]
                if sources[key]['body'] == previous_role['body']:
                    continue
                # Save a private role in the same transaction as the Family. Other
                # families continue referencing the original role.
                role_id = "template_" + secrets.token_hex(6)
                stamp = now()
                rows[role_id] = {**{k:deepcopy(previous_role[k]) for k in CONTENT},
                    'template_id':role_id, 'body':sources[key]['body'], 'version':1,
                    'created_by':actor,'updated_by':actor,'created_at':stamp,'updated_at':stamp}
                body['role_templates'][key] = role_id
                bound[key] = 1
        identity = template_id or "template_" + secrets.token_hex(6)
        value = {
            **{k: deepcopy(template[k]) for k in CONTENT},
            'dependency_versions': template.get('dependency_versions', {}),
            **{key: previous.get(key) if previous else None for key in
               ("installed_from_store_id", "installed_store_version", "installed_store_hash")},
            "template_id": identity,
            "builtin_key": previous.get("builtin_key") if previous else None,
            "builtin_source": previous.get("builtin_source") if previous else None,
            "version": int(previous["version"]) + 1 if previous else 1,
            "created_at": previous["created_at"] if previous else now(),
            "created_by": previous["created_by"] if previous else actor,
            "updated_at": now(),
            "updated_by": actor,
        }
        rows[identity] = value
        _write(connection, rows.values())
        return value


def _references(connection, template_id):
    return [dict(row) for row in connection.execute(
        "SELECT DISTINCT t.template_id,t.title FROM template_dependencies d JOIN templates t "
        "ON t.template_id=d.template_id AND t.version=d.template_version WHERE d.dependency_id=%s "
        "ORDER BY t.template_id", (template_id,))]


def references(template_id):
    with database().read() as connection:
        return _references(connection,template_id)


def delete(template_id, confirmed_reference_ids=None):
    from .registry import TemplateError

    with database().transaction("templates") as connection:
        template_id = resolve_id(connection, template_id)
        refs=_references(connection,template_id)
        if {row['template_id'] for row in refs} != set(confirmed_reference_ids or []):
            raise TemplateError('请确认这些引用模板：'+'、'.join(f"{row['title']} ({row['template_id']})" for row in refs))
        if not connection.execute(
            "DELETE FROM templates WHERE template_id=%s RETURNING template_id",
            (template_id,),
        ).fetchone():
            raise KeyError(template_id)


def restore(template_id, actor):
    from .registry import TemplateError

    with database().transaction("templates") as connection:
        template_id = resolve_id(connection, template_id)
        source = connection.execute(
            "SELECT declaration, content_hash FROM builtin_template_sources WHERE template_id=%s",
            (template_id,),
        ).fetchone()
        if source is None:
            raise TemplateError("只能恢复已发布安装的内置模板")
        template = source["declaration"]
        previous = connection.execute("SELECT * FROM templates WHERE template_id=%s",(template_id,)).fetchone()
        previous = with_pins(connection, previous) if previous else None
        last = connection.execute("SELECT max(version) AS v FROM template_versions WHERE template_id=%s",
                                  (template_id,)).fetchone()['v']
        value = {
            **template,
            "builtin_source": source["content_hash"],
            "version": int(previous["version"]) + 1 if previous else 1,
            "created_at": previous["created_at"] if previous else now(),
            "created_by": previous["created_by"] if previous else actor,
            "updated_at": now(),
            "updated_by": actor,
        }
        value["version"] = (last or 0) + 1
        _write(connection, [value])
        return value
