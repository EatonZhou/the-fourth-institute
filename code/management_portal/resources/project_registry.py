"""The Project registry, stored in PostgreSQL (decision_86aed2f0e8c7).

The Project document and the knowledge-tags singleton share the registry lock.
``tag_vocab`` in the read projection comes from that singleton, never a second
persisted copy.
"""
from __future__ import annotations
from management_common.canonical_json import canonical_json_digest
from management_common.portal.paths import path as portal_path
from management_common.resource.identity import get_resource_type_registry

import copy
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from management_portal.resources.registry_store import (
    announce_registry_changes,
    get_registry_store,
    registry_change_key,
)

COLLECTION = "project_registry"
DOCUMENT_ID = "projects"
KNOWLEDGE_TAGS_ID = "knowledge_tags_7d4e9a2c6f10"
SCHEMA_VERSION = 1
CHANGE_PATH = registry_change_key(COLLECTION, DOCUMENT_ID)
PROJECTS_ROOT = portal_path("projects")
# A Project's ID is its only name (decision_4648f7fa3295): 1-80 letters (Chinese
# included), digits and ``_ . @ + -``.  A record has no separate display name.
PROJECT_ID = re.compile(r"[\w.@+-]{1,80}")
# Reserve the full syntax, including prefixes that have no provider yet.
# Persisted names still need to be readable so their owners can rename them.
_id_rules = get_resource_type_registry().metadata
RESERVED_PROJECT_ID = re.compile(rf"{_id_rules['type_pattern']}_{_id_rules['code_pattern']}")
# The fields Portal reads.  Any other field -- a display ``name``, the legacy
# ``db_name`` -- is a copy nothing keeps current, so the registry refuses it.
# ``created_by``/``created_for`` say who created the Project (and for which
# User); the permission system reads them (decision_b820faf42218 §5.7).
PROJECT_FIELDS = frozenset({"id", "status", "project_type", "description", "path", "ddl", "tags", "created_by", "created_for", "directory"})

from management_common.state.notifications import GenerationCache
_project_cache = GenerationCache(max_entries=128)


def empty_registry() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "status_vocab": [], "tag_vocab": [], "projects": []}


def _normalized(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise RuntimeError("Project registry must be an object")
    payload = dict(document)
    for key in ("status_vocab", "tag_vocab", "projects"):
        if key not in payload and key != "projects":
            payload[key] = []
        elif not isinstance(payload.get(key), list):
            raise RuntimeError(f"Project registry {key} must be an array")
    if any(not isinstance(item, dict) for item in payload["projects"]):
        raise RuntimeError("Project registry projects entries must be objects")
    return payload


def _only_known_fields(payload: dict[str, Any]) -> dict[str, Any]:
    for item in payload['projects']:
        identifier = item.get('id')
        directory = item.get('directory')
        if (not isinstance(identifier, str) or not PROJECT_ID.fullmatch(identifier)
                or not isinstance(directory, dict) or set(directory) != {'owner_id'}
                or directory['owner_id'] != identifier):
            raise ValueError('Project directory requires its Project owner ID')
    extra = [
        f"{item.get('id') or '?'}.{key}"
        for item in payload["projects"] if isinstance(item, dict)
        for key in item if key not in PROJECT_FIELDS
    ]
    if extra:
        raise ValueError(
            f"项目登记只有 {', '.join(sorted(PROJECT_FIELDS))} 这些字段，项目 ID 就是项目名称；"
            f"多余字段：{', '.join(extra)}"
        )
    return payload


def _cached_read(projection, reader):
    """Use the same commit boundary for list and point reads."""
    store = get_registry_store()
    def load_current():
        return reader(store)

    if store.database._current_connection() is not None:
        return load_current()
    from management_common.state.notifications import generations
    key = f"{store.database.schema}:registry:{COLLECTION}"
    return _project_cache.read((store.database.dsn, key, projection), (key,), load_current,
                               clock=generations(store.database.dsn))


def load() -> dict[str, Any]:
    """The current registry; an empty registry when none was ever written."""
    return copy.deepcopy(_cached_read(None, _read_project_registry))


def revision() -> int:
    return get_registry_store().revision(COLLECTION)


def projects() -> list[dict[str, Any]]:
    return copy.deepcopy(_cached_read(None, _read_project_registry)["projects"])


def clean_new_project_id(value: object) -> str:
    project_id = str(value or "").strip()
    if not PROJECT_ID.fullmatch(project_id):
        raise ValueError("项目名称只能使用 1 到 80 个字母（包括中文）、数字或 _ . @ + -")
    if RESERVED_PROJECT_ID.fullmatch(project_id):
        raise ValueError("项目名称就是项目 ID，请填写实际项目名，避开“资源类型_12 位小写十六进制码”格式。")
    return project_id


def require_name_available(project_id: str) -> None:
    from management_common.feature_contributions import contributions
    for _feature, check in contributions("project.name_available"):
        check(project_id)


@contextmanager
def deleting_project(project_id, *, connection):
    """Lock the registration and commit its removal with the domain deletion receipt."""
    store = get_registry_store()
    from management_common.state import deletions
    from management_portal.hatg.kernel import current_instruction_id
    from uuid import uuid4
    cause = current_instruction_id() or "delete-project:" + uuid4().hex
    with deletions.operation("SocietyService", cause), store.writer(COLLECTION, connection=connection) as writer:
        document = writer.get(COLLECTION, DOCUMENT_ID)
        projects = document["projects"] if document else []
        record = next((p for p in projects if p.get("id") == project_id), None)
        if record is None:
            raise KeyError("project not found in registry")

        def retire(receipt):
            writer.put(COLLECTION, DOCUMENT_ID, {
                **document, "projects": [p for p in projects if p.get("id") != project_id],
            })
            from .project_deletion_plan import freeze
            freeze(connection, project_id, record, receipt, cause)

        yield record, retire


def projects_readonly() -> list[dict[str, Any]]:
    """Persisted Project facts without cache refresh or owner migrations.

    Permission previews need the projects, not the tags projection. An absent
    document in an installed registry means no projects have been registered.
    Storage/format failures are propagated instead of becoming empty facts.
    """
    _revision, documents = get_registry_store().readonly_snapshot(COLLECTION)
    return copy.deepcopy(_validated_projects(documents.get(DOCUMENT_ID)))


def project_ids_in_transaction(connection) -> set[str]:
    """Check Workbench destinations on the caller's directory transaction."""
    from .lifecycle_record_store import TABLES

    schema = get_registry_store().database.schema
    row = connection.execute(
        f'SELECT document_json FROM "{schema}".{TABLES[COLLECTION]} WHERE collection=%s AND document_id=%s',
        (COLLECTION, DOCUMENT_ID),
    ).fetchone()
    return {item["id"] for item in _validated_projects(row["document_json"] if row else None)}


def _validated_projects(document):
    if document is None:
        return []
    projects = _only_known_fields(_normalized(document))['projects']
    identifiers = set()
    for project in projects:
        identifier = project.get('id')
        if not isinstance(identifier, str) or not PROJECT_ID.fullmatch(identifier) or identifier in identifiers:
            raise RuntimeError('Invalid or duplicate Project identity in readonly facts')
        identifiers.add(identifier)
    return projects


def registered_project_ids(identifiers: set[str]) -> set[str]:
    """Read only requested Project names. Their authoritative title is the name."""
    from .registry_store import collection_table

    if not identifiers:
        return set()
    with get_registry_store().database.read_current() as connection:
        rows = connection.execute(f"""
            SELECT item->>'id' AS id FROM {collection_table(COLLECTION)},
                   LATERAL jsonb_array_elements(document_json->'projects') AS item
             WHERE collection=%s AND document_id=%s AND item->>'id'=ANY(%s)
        """, (COLLECTION, DOCUMENT_ID, sorted(identifiers)))
        return {row["id"] for row in rows}


def project(project_id: str) -> dict[str, Any] | None:
    target = str(project_id or "").strip()
    if not PROJECT_ID.fullmatch(target):
        return None

    def read_one(store):
        # Keep the existing document and first-match semantics. Only the
        # requested record crosses the DB boundary and needs path conversion.
        from management_common.location_records import located_record
        from .registry_store import collection_table

        with store.database.read_current() as connection:
            row = connection.execute(f"""
                SELECT jsonb_typeof(document_json->'projects') AS shape,
                       jsonb_path_query_first(document_json, '$.projects[*] ? (@.id == $id)',
                                              jsonb_build_object('id', %s::text)) AS item
                  FROM {collection_table(COLLECTION)}
                 WHERE collection=%s AND document_id=%s
            """, (target, COLLECTION, DOCUMENT_ID)).fetchone()
        if row is None:
            return None
        if row["shape"] != "array":
            raise RuntimeError("Project registry projects must be an array")
        if row["item"] is None:
            return None
        item = located_record(row["item"])
        _only_known_fields({"projects": [item]})
        return item

    return copy.deepcopy(_cached_read(target, read_one))


def tags() -> list[dict[str, Any]]:
    def read_tags(store):
        return _tags(store.get(COLLECTION, KNOWLEDGE_TAGS_ID))["tags"]
    return copy.deepcopy(_cached_read(("tags",), read_tags))


TAG_ID = re.compile(r"^[a-z][a-z0-9_]*$")
TAG_FIELDS = ("id", "folder", "description", "param")


class TagsChanged(Exception):
    """The tags changed since the version the caller read."""

    def __init__(self, current_version: str) -> None:
        super().__init__("Project tags changed")
        self.current_version = current_version


def tags_version(tags: list[dict[str, Any]]) -> str:
    """A content token of the tag list: only tag changes move it."""
    return canonical_json_digest(tags)[:16]


def _tag_document(tags: object) -> dict[str, Any]:
    if not isinstance(tags, list) or any(not isinstance(item, dict) for item in tags):
        raise RuntimeError("Knowledge tags must be an array of objects")
    return {"resource_id": KNOWLEDGE_TAGS_ID, "tags": copy.deepcopy(tags), "version": tags_version(tags)}


def _tags(configuration):
    if configuration is None:
        return _tag_document([])
    if configuration != _tag_document(configuration.get("tags")):
        from .errors import ResourceOperationError
        raise ResourceOperationError("instruction.conflict", "知识标签单例数据不一致", 409,
                                     details={"resource_id": KNOWLEDGE_TAGS_ID})
    return configuration


def _read_project_registry(reader):
    records = reader.get_many(COLLECTION, [DOCUMENT_ID, KNOWLEDGE_TAGS_ID])
    document = records.get(DOCUMENT_ID, empty_registry())
    return _only_known_fields(_normalized({**document, "tag_vocab": _tags(records.get(KNOWLEDGE_TAGS_ID))["tags"]}))


def knowledge_tags_configuration() -> dict[str, Any]:
    return _tags(get_registry_store().get(COLLECTION, KNOWLEDGE_TAGS_ID))


def normalized_tags(value: object) -> list[dict[str, Any]]:
    """Validate a whole tag list: unique IDs and folders, one knowledge_base folder each."""
    if not isinstance(value, list):
        raise ValueError("tags 必须是标签对象的数组")
    output: list[dict[str, Any]] = []
    ids: set[str] = set()
    folders: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("每个标签都必须是对象")
        unknown = sorted(set(item) - set(TAG_FIELDS))
        if unknown:
            raise ValueError(f"标签只能包含 id、folder、description 与 param：{', '.join(unknown)}")
        tag_id = str(item.get("id") or "").strip()
        if not TAG_ID.fullmatch(tag_id):
            raise ValueError(f"标签 ID 以小写字母开头，只含小写字母、数字和下划线：{tag_id!r}")
        folder = str(item.get("folder") or tag_id).strip()
        if folder in {".", ".."} or "/" in folder or "\\" in folder or folder.startswith("."):
            raise ValueError(f"标签 {tag_id} 的 folder 必须是 knowledge_base 下的一层目录名：{folder!r}")
        description = str(item.get("description") or "").strip()
        if not description:
            raise ValueError(f"标签 {tag_id} 需要 description")
        if tag_id in ids:
            raise ValueError(f"标签 ID 重复：{tag_id}")
        if folder in folders:
            raise ValueError(f"标签 folder 重复：{folder}")
        ids.add(tag_id)
        folders.add(folder)
        entry: dict[str, Any] = {"id": tag_id, "folder": folder, "description": description}
        param = str(item.get("param") or "").strip()
        if param:
            entry["param"] = param
        output.append(entry)
    return output


def replace_tags(value: object, *, expected_version: str | None = None) -> list[dict[str, Any]]:
    """Replace the whole tag list; ``expected_version`` guards against a concurrent change."""
    clean = normalized_tags(value)
    if expected_version is None:
        raise ValueError("知识标签更新必须提供 expected_version")
    store = get_registry_store()
    with store.writer(COLLECTION) as writer:
        current = _tags(writer.get(COLLECTION, KNOWLEDGE_TAGS_ID))
        if str(expected_version) != current["version"]:
            raise TagsChanged(current["version"])
        updated = _tag_document(clean)
        if updated != current:
            writer.put(COLLECTION, KNOWLEDGE_TAGS_ID, updated)
            store.database.after_commit(_project_cache.clear)
    # Both Project metadata and the singleton index read this shared owner.
    # Notify the registry document so Project does not treat the config ID as
    # an individual Project deletion.
    announce_registry_changes(COLLECTION, {DOCUMENT_ID: "updated"})
    return copy.deepcopy(clean)


def tag_folder_map() -> dict[str, str]:
    output: dict[str, str] = {}
    for item in tags():
        tag_id = str(item.get("id") or "").strip()
        folder = str(item.get("folder") or "").strip()
        if tag_id and folder:
            output[tag_id] = folder
    return output


def runtime_path(raw_path: object) -> Path | None:
    """Resolve the registered area reference or canonical absolute location."""
    text = str(raw_path or "").strip()
    if not text:
        return None
    if text.startswith(("{$", "${")):
        raise ValueError("项目注册路径不能使用变量占位符；请填写区域引用或规范绝对路径")
    from management_common.instance.locations import current_instance
    return current_instance().resolve(text)


def project_roots() -> list[tuple[str, Path]]:
    """``(project_id, directory)`` pairs, the most specific directory first."""
    output: list[tuple[str, Path]] = []
    for item in projects():
        project_id = str(item.get("id") or "").strip()
        path = runtime_path(item.get("path"))
        if project_id and path is not None:
            output.append((project_id, path))
    output.sort(key=lambda value: len(str(value[1])), reverse=True)
    return output


@contextmanager
def mutate(*, before_commit: Callable[[dict[str, Any], Any], None] | None = None) -> Iterator[dict[str, Any]]:
    """Change the registry in place inside one locked transaction.

    The yielded payload is written when the block finishes without an
    exception; an exception leaves the registry unchanged.  ``before_commit``
    gets the written registry and the open transaction, for records that
    commit with it (a new Project's place in the permission trees).
    """
    store = get_registry_store()
    changed = False
    with store.writer(COLLECTION) as writer:
        before = _read_project_registry(writer)
        payload = copy.deepcopy(before)
        yield payload
        after = _only_known_fields(_normalized(payload))
        if after["tag_vocab"] != before["tag_vocab"]:
            raise ValueError("知识标签请通过配置资源及 expected_version 更新")
        if after != before or writer.get(COLLECTION, DOCUMENT_ID) is None:
            writer.put(COLLECTION, DOCUMENT_ID, {k: v for k, v in after.items() if k != "tag_vocab"})
            changed = True
        if before_commit is not None:
            before_commit(after, writer.connection)
    if changed:
        store.database.after_commit(_project_cache.clear)
        announce_registry_changes(COLLECTION, {DOCUMENT_ID: "updated"})


def replace(payload: dict[str, Any]) -> None:
    """Write a whole registry (initial import and test fixtures)."""
    clean = _only_known_fields(_normalized(copy.deepcopy(payload)))
    configuration = _tag_document(clean.pop("tag_vocab"))
    with get_registry_store().writer(COLLECTION) as writer:
        # Explicit import replaces both owner documents in one transaction.
        # Normal Project edits cannot mutate the configuration projection.
        writer.put(COLLECTION, DOCUMENT_ID, clean)
        writer.put(COLLECTION, KNOWLEDGE_TAGS_ID, configuration)
    clear_cache()
    announce_registry_changes(COLLECTION, {DOCUMENT_ID: "updated"})


def clear_cache() -> None:
    """Drop cached registry reads after a write that bypassed ``update`` (import, Project rename)."""
    _project_cache.clear()
