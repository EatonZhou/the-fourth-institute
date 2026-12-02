#!/usr/bin/env python3
"""Knowledge item operations for TFI Portal.

List queries are owned by the Portal resource index, and parsing the Knowledge
sources by knowledge_source. This module resolves items and their files, builds
the link graphs, registers, updates and deletes items, and migrates Knowledge
IDs; HTTP handlers, the Knowledge ResourceService provider and the unified-ID
Skill call it.
"""
from __future__ import annotations

import os
import re
import secrets
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote, unquote

import yaml

from management_common.filesystem_paths import filesystem_path, logical_path
from management_common.knowledge.metadata import document_metaness
from management_common.knowledge.resource_types import MUTABLE_RESOURCE_TYPES
from management_common.resource.identity import get_resource_type_registry
from management_portal import permission_system
from management_portal.resources.errors import ResourceVersionConflict
from management_common.text_values import strip_quotes

from management_portal.resources import get_resource_service
from management_portal.resources.locking import resource_mutation_lock
from management_portal.resources.knowledge_move_locks import knowledge_identity_lock
from management_portal.resources import resource_views

from knowledge_board_lan.knowledge_details import _article_item_record, _indexed_item_files
from knowledge_board_lan.knowledge_source import (
    _EDITABLE_TEXT_FILE_EXTENSIONS,
    _FILE_ID_TO_PATH,
    _LOCK,
    _MD_CACHE,
    _TEXT_FILE_EXTENSIONS,
    _VALID_ITEM_FILE_EXTENSIONS,
    _candidate_markdown_files,
    _choose_primary_file,
    _entry_specs,
    _file_id_for_path,
    _file_kind,
    _file_language,
    _get_tag_config,
    _indexed_knowledge_record_owns_path,
    _nested_file_address,
    _parse_front_matter,
    _parse_projects_yaml,
    _read_file_text,
    _yaml_front_matter,
    is_canonical_kb_id,
    knowledge_metadata_id,
    knowledge_version_record,
    public_item_record,
)
from knowledge_board_lan.knowledge_versions import _knowledge_version_recovery_source, replace_knowledge_body, stamp_knowledge_version
from skill_board_lan import skill_backend

_ITEM_GRAPH_CACHE: dict[str, dict] = {}
_KNOWLEDGE_GRAPH_CACHE: dict[str, dict] = {}
_ITEM_GRAPH_CACHE_TTL_SECONDS = 30
_GRAPH_CACHE_MAX_ENTRIES = 128
_MAX_REGISTERED_ITEM_CHARS = 2_000_000
_UNIFIED_SKILL_TYPE = "skill"


def _prune_graph_cache(cache: dict[str, dict], now: float) -> None:
    """Reclaim expired and oldest-published entries while holding ``_LOCK``."""
    expired = [
        key for key, entry in cache.items()
        if now - float(entry.get("created_at") or 0) > _ITEM_GRAPH_CACHE_TTL_SECONDS
    ]
    for key in expired:
        del cache[key]
    while len(cache) > _GRAPH_CACHE_MAX_ENTRIES:
        del cache[next(iter(cache))]


_GRAPH_CACHE_GENERATION = 0


def _invalidate_graph_caches() -> None:
    global _GRAPH_CACHE_GENERATION
    with _LOCK:
        _GRAPH_CACHE_GENERATION += 1
        _ITEM_GRAPH_CACHE.clear()
        _KNOWLEDGE_GRAPH_CACHE.clear()


def _graph_cache_get(
    cache: dict[str, dict], key: str, *, refresh: bool = False,
) -> tuple[dict | None, int]:
    with _LOCK:
        _prune_graph_cache(cache, time.time())
        cached = None if refresh else cache.get(key)
        payload = dict(cached.get("payload") or {}) if cached is not None else None
        return payload, _GRAPH_CACHE_GENERATION


def _graph_cache_store(cache: dict[str, dict], key: str, payload: dict, *, generation: int) -> None:
    with _LOCK:
        # A mutation may have cleared the caches while this graph was built.
        # Do not republish it or overwrite a post-mutation graph.
        if generation != _GRAPH_CACHE_GENERATION:
            return
        now = time.time()
        # Refreshing an existing key gives it a new publication position.
        cache.pop(key, None)
        cache[key] = {"created_at": now, "payload": payload}
        _prune_graph_cache(cache, now)


def _id_from_name(name: str, item_type: str) -> str:
    match = re.search(
        rf"(?:^|__){re.escape(item_type)}_([A-Za-z0-9]+)(?=$|__|\.)",
        name,
    )
    return f"{item_type}_{match.group(1)}" if match else ""


def _set_frontmatter_kb_id(text: str, kb_id: str) -> str:
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    clean = text[len(bom):]
    lines = clean.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in clean[:4096] else "\n"
    if lines and lines[0].strip() == "---":
        end = next(
            (index for index, line in enumerate(lines[1:400], start=1) if line.strip() == "---"),
            None,
        )
        if end is not None:
            identity_lines = [
                index
                for index in range(1, end)
                if re.match(r"^\s*(?:id|kb_id)\s*:", lines[index])
            ]
            insert_at = identity_lines[0] if identity_lines else 1
            indent = (
                re.match(r"^(\s*)", lines[insert_at]).group(1)
                if identity_lines
                else ""
            )
            for index in reversed(identity_lines):
                del lines[index]
            lines.insert(insert_at, f"{indent}kb_id: {kb_id}{newline}")
            return bom + "".join(lines)
    return f"{bom}---{newline}kb_id: {kb_id}{newline}---{newline}{newline}{clean.lstrip()}"


def _write_text_atomic(path: Path, text: str) -> None:
    mode = filesystem_path(path).stat().st_mode & 0o7777
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    )
    try:
        from management_common.file.permissions import prepare_atomic_permissions
        with filesystem_path(temporary).open("x", encoding="utf-8") as stream:
            prepare_atomic_permissions(temporary, path, mode)
            stream.write(text)
        os.replace(filesystem_path(temporary), filesystem_path(path))
    finally:
        try:
            filesystem_path(temporary).unlink()
        except FileNotFoundError:
            pass


def _raw_knowledge_entries() -> tuple[list[dict], list[Path]]:
    allowed_types, tag_folder_map, _folder_to_type, _config_hash = _get_tag_config()
    records: list[dict] = []
    knowledge_roots: list[Path] = []
    seen_paths: set[Path] = set()
    for project in _parse_projects_yaml():
        project_id = str(project.get("id") or "").strip()
        project_path = str(project.get("path") or "").strip()
        if not project_id or not project_path:
            continue
        knowledge_root = Path(project_path).expanduser() / "knowledge_base"
        if not filesystem_path(knowledge_root).is_dir():
            continue
        knowledge_roots.append(knowledge_root.resolve())
        for item_type in allowed_types:
            tag_root = knowledge_root / (tag_folder_map.get(item_type) or item_type)
            if not filesystem_path(tag_root).is_dir():
                continue
            for entry_root, primary_path, _entry_files in _entry_specs(tag_root, item_type):
                resolved = primary_path.resolve()
                if resolved in seen_paths:
                    continue
                seen_paths.add(resolved)
                text = _read_file_text(str(resolved))
                meta, _body = _parse_front_matter(text)
                metadata_id = knowledge_metadata_id(meta)
                inferred_id = (
                    metadata_id
                    or _id_from_name(entry_root.name, item_type)
                    or _id_from_name(primary_path.name, item_type)
                )
                records.append(
                    {
                        "type": item_type,
                        "project": project_id,
                        "path": resolved,
                        "tag_root": tag_root.resolve(),
                        "entry_root": entry_root.resolve(),
                        "metadata_id": metadata_id,
                        "previous_id": inferred_id,
                    }
                )

    return records, knowledge_roots


def scan_knowledge_ids(*, apply: bool = False) -> dict:
    with _LOCK:
        records, knowledge_roots = _raw_knowledge_entries()
        owners: dict[str, list[int]] = {}
        for index, record in enumerate(records):
            current = str(record.get("metadata_id") or "")
            previous = str(record.get("previous_id") or "")
            item_type = str(record.get("type") or "")
            candidate = current or previous
            if is_canonical_kb_id(candidate, item_type):
                record["candidate_id"] = candidate
                owners.setdefault(candidate, []).append(index)

        duplicate_ids = {kb_id for kb_id, indexes in owners.items() if len(indexes) > 1}
        used_ids = {kb_id for kb_id, indexes in owners.items() if len(indexes) == 1}
        assignments: list[dict] = []
        for record in records:
            item_type = str(record.get("type") or "")
            current = str(record.get("metadata_id") or "")
            reason = ""
            if not current:
                reason = "missing"
            elif not is_canonical_kb_id(current, item_type):
                reason = "invalid"
            elif current in duplicate_ids:
                reason = "duplicate"
            elif str(record.get("candidate_id") or "") in duplicate_ids:
                reason = "duplicate"
            if not reason:
                continue
            candidate = str(record.get("candidate_id") or "")
            if not candidate or candidate in duplicate_ids:
                candidate = get_resource_service().new_id(item_type, used_ids)
            used_ids.add(candidate)
            assignments.append(
                {
                    **record,
                    "reason": reason,
                    "new_id": candidate,
                }
            )

        companion_conflicts: list[dict] = []
        companion_moves: list[tuple[Path, Path]] = []
        for assignment in assignments:
            previous_id = str(assignment.get("previous_id") or "")
            if not previous_id:
                continue
            path = Path(assignment["path"])
            tag_root = Path(assignment["tag_root"])
            entry_root = Path(assignment["entry_root"])
            if entry_root != tag_root or path.parent != tag_root:
                continue
            source = tag_root / previous_id
            target = tag_root / str(assignment["new_id"])
            if not filesystem_path(source).is_dir():
                continue
            if filesystem_path(target).exists():
                companion_conflicts.append(
                    {"source": str(source), "target": str(target)}
                )
            else:
                companion_moves.append((source, target))

        if apply and companion_conflicts:
            raise ValueError(
                f"Knowledge ID migration blocked by {len(companion_conflicts)} companion-directory conflict(s)"
            )

        rewritten_reference_files = 0
        if apply:
            for assignment in assignments:
                path = Path(assignment["path"])
                _write_text_atomic(
                    path,
                    _set_frontmatter_kb_id(
                        _read_file_text(str(path)), str(assignment["new_id"])
                    ),
                )
            for source, target in companion_moves:
                filesystem_path(source).rename(filesystem_path(target))

            replacements: dict[str, list[dict]] = {}
            for assignment in assignments:
                previous_id = str(assignment.get("previous_id") or "")
                if previous_id and previous_id != assignment["new_id"]:
                    replacements.setdefault(previous_id, []).append(assignment)
            for knowledge_root in knowledge_roots:
                project = next(
                    (
                        str(record.get("project") or "")
                        for record in records
                        if Path(record["path"]).is_relative_to(knowledge_root)
                    ),
                    "",
                )
                for path in (logical_path(item) for item in filesystem_path(knowledge_root).rglob("*")):
                    if not filesystem_path(path).is_file() or path.suffix.lower() not in _TEXT_FILE_EXTENSIONS:
                        continue
                    try:
                        original = filesystem_path(path).read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        continue
                    updated = original
                    for previous_id, candidates in replacements.items():
                        selected = candidates[0] if len(candidates) == 1 else next(
                            (
                                candidate
                                for candidate in candidates
                                if str(candidate.get("project") or "") == project
                            ),
                            None,
                        )
                        if selected:
                            updated = updated.replace(previous_id, str(selected["new_id"]))
                    if updated != original:
                        _write_text_atomic(path, updated)
                        rewritten_reference_files += 1

            _MD_CACHE.clear()
            _invalidate_graph_caches()
            _FILE_ID_TO_PATH.clear()
            skill_backend._MD_CACHE.clear()

        return {
            "schema": "tfi.knowledge_identity_scan.v1",
            "apply": bool(apply),
            "knowledge_count": len(records),
            "unchanged_count": len(records) - len(assignments),
            "changed_count": len(assignments),
            "missing_count": sum(item["reason"] == "missing" for item in assignments),
            "invalid_count": sum(item["reason"] == "invalid" for item in assignments),
            "duplicate_id_count": len(duplicate_ids),
            "duplicate_entry_count": sum(item["reason"] == "duplicate" for item in assignments),
            "companion_move_count": len(companion_moves),
            "companion_conflict_count": len(companion_conflicts),
            "companion_conflicts": companion_conflicts,
            "rewritten_reference_files": rewritten_reference_files,
            "assignments": [
                {
                    "path": str(item["path"]),
                    "project": item["project"],
                    "type": item["type"],
                    "previous_id": item["previous_id"],
                    "new_id": item["new_id"],
                    "reason": item["reason"],
                }
                for item in assignments
            ],
        }


def resource_index_snapshot(
    *,
    active_only: bool = True,
    semantic_search_id: str = "",
    offset: int = 0,
    limit: int | None = None,
    refresh: bool = False,
    wait_seconds: float = 0,
    actor: str = "",
) -> dict:
    return resource_views.knowledge_index(
        active_only=active_only,
        semantic_search_id=semantic_search_id,
        offset=offset,
        limit=limit,
        refresh=refresh,
        wait_seconds=wait_seconds,
        actor=actor,
        service=get_resource_service(),
    )


_ITEM_LINK_FIELDS = ("source", "related", "supersedes", "derived_from")


def _item_links_from_text(text: str) -> dict[str, list[str]]:
    """Read the standard links block without requiring a YAML dependency."""
    links = {field: [] for field in _ITEM_LINK_FIELDS}
    lines = str(text or "").splitlines()
    if not lines or lines[0].strip() != "---":
        return links

    in_links = False
    current_field = ""
    for raw in lines[1:400]:
        if raw.strip() == "---":
            break
        if raw and not raw.startswith((" ", "\t")):
            in_links = raw.strip() == "links:"
            current_field = ""
            continue
        if not in_links:
            continue
        field_match = re.match(r"^\s{2,}([A-Za-z_]+):\s*(.*)$", raw)
        if field_match:
            field = field_match.group(1).strip()
            current_field = field if field in links else ""
            inline = field_match.group(2).strip()
            if current_field and inline.startswith("[") and inline.endswith("]"):
                links[current_field].extend(
                    strip_quotes(value.strip())
                    for value in inline[1:-1].split(",")
                    if value.strip()
                )
            continue
        value_match = re.match(r"^\s{2,}-\s*(.+?)\s*$", raw)
        if value_match and current_field:
            value = strip_quotes(value_match.group(1))
            if value:
                links[current_field].append(value)
    return links


def _item_graph_records(actor: str) -> dict[str, dict]:
    """Project all caller-visible graph records, including later index pages."""

    payload = resource_views.knowledge_query(actor=actor, service=get_resource_service())
    records: dict[str, dict] = {}
    for raw in payload.get("resources") or []:
        if not isinstance(raw, dict):
            continue
        kb_id = str(raw.get("resource_id") or "").strip()
        if not kb_id or "knowledge" not in set(raw.get("facets") or []):
            continue
        attributes = (
            raw.get("attributes")
            if isinstance(raw.get("attributes"), dict)
            else {}
        )
        project_ids = attributes.get("project_ids") or []
        source = raw.get("source") if isinstance(raw.get("source"), dict) else {}
        records[kb_id] = {
            "kb_id": kb_id,
            "title": str(raw.get("title") or attributes.get("filename") or kb_id),
            "type": str(attributes.get("type") or raw.get("resource_type") or "other"),
            "project": str(project_ids[0]) if project_ids else "",
            "importance": int(attributes.get("importance") or 0),
            "path": str(source.get("path") or ""),
        }
    return records


def build_item_graph(item_id: str, *, max_depth: int = 2, actor: str = "") -> dict:
    """Return the outbound knowledge-item link graph rooted at ``item_id``.

    Only registered knowledge-item IDs become graph nodes. URLs and file paths
    remain valid frontmatter links but do not form clickable Knowledge cards.
    """
    clean_id = str(item_id or "").strip()
    if not clean_id:
        raise ValueError("kb_id required")
    depth_limit = max(1, min(int(max_depth or 2), 2))
    # ResourceService reads must retain the authenticated caller. Cache entries
    # may only be reused within that caller's view, and root access is rechecked.
    cache_key = f"{actor}:{clean_id}:{depth_limit}"
    cached, generation = _graph_cache_get(_ITEM_GRAPH_CACHE, cache_key)
    root = resolve_item_record(clean_id, active_only=False, actor=actor)
    if cached is not None:
        return cached

    records_by_kb_id = _item_graph_records(actor)

    def public_record(record: dict, depth: int) -> dict:
        kb_id = str(record.get("kb_id") or "")
        return {
            "kb_id": kb_id,
            "title": str(record.get("title") or record.get("filename") or ""),
            "type": str(record.get("type") or "other"),
            "project": str(record.get("project") or ""),
            "importance": int(record.get("importance") or 0),
            "depth": depth,
        }

    root_kb_id = str(root.get("kb_id") or "").strip()
    if not root_kb_id:
        raise KeyError("knowledge item not found")
    root_index_record = records_by_kb_id.get(root_kb_id, root)
    node_depths = {root_kb_id: 0}
    node_records = {root_kb_id: root_index_record}
    edges: list[dict] = []
    seen_edges: set[tuple[str, str, str]] = set()
    unresolved_links = 0
    unresolved_links_by_source: dict[str, int] = {}
    frontier = [root_kb_id]

    for source_depth in range(depth_limit):
        next_frontier: list[str] = []
        for source_kb_id in frontier:
            source_record = node_records.get(source_kb_id)
            if not source_record:
                continue
            source_path = Path(str(source_record.get("path") or ""))
            if source_kb_id == root_kb_id and not filesystem_path(source_path).is_file():
                source_path = Path(str(root.get("path") or ""))
            if not filesystem_path(source_path).is_file():
                continue
            item_links = _item_links_from_text(_read_file_text(str(source_path)))
            for relation, values in item_links.items():
                for raw_target in values:
                    target_key = str(raw_target or "").strip()
                    target_record = records_by_kb_id.get(target_key)
                    if not target_record:
                        unresolved_links += 1
                        unresolved_links_by_source[source_kb_id] = (
                            unresolved_links_by_source.get(source_kb_id, 0) + 1
                        )
                        continue
                    target_kb_id = str(target_record.get("kb_id") or "").strip()
                    if not target_kb_id:
                        continue
                    edge_key = (source_kb_id, target_kb_id, relation)
                    if edge_key not in seen_edges:
                        seen_edges.add(edge_key)
                        edges.append({
                            "source": source_kb_id,
                            "target": target_kb_id,
                            "relation": relation,
                            "depth": source_depth + 1,
                        })
                    if target_kb_id not in node_depths:
                        node_depths[target_kb_id] = source_depth + 1
                        node_records[target_kb_id] = target_record
                        if source_depth + 1 < depth_limit:
                            next_frontier.append(target_kb_id)
        frontier = next_frontier

    nodes = [
        public_record(node_records[kb_id], depth)
        for kb_id, depth in sorted(node_depths.items(), key=lambda pair: (pair[1], str(node_records[pair[0]].get("title") or "")))
    ]
    payload = {
        "root_id": root_kb_id,
        "root_kb_id": root_kb_id,
        "max_depth": depth_limit,
        "nodes": nodes,
        "edges": edges,
        "unresolved_links": unresolved_links,
        "_unresolved_links_by_source": unresolved_links_by_source,
    }
    _graph_cache_store(_ITEM_GRAPH_CACHE, cache_key, payload, generation=generation)
    return dict(payload)


def build_knowledge_graph(*, actor: str, refresh: bool = False, max_nodes: int = 5000) -> dict:
    """Return the real link graph for the Knowledge surface.

    The Resource Index remains the owner of the public node list. Edges are
    read from the standard ``links`` frontmatter block of each registered item;
    inferred text similarity is intentionally not used here. Nodes and paths
    share one caller-visible index result; caches belong to that caller's view.
    """
    actor = str(actor or "").strip()
    if not actor:
        raise ValueError("actor required")
    node_limit = max(1, min(int(max_nodes or 5000), 5000))
    cache_key = f"{actor}:all:{node_limit}"
    cached, generation = _graph_cache_get(_KNOWLEDGE_GRAPH_CACHE, cache_key, refresh=refresh)
    if cached is not None:
        return cached

    graph_records = resource_views.knowledge_graph_records(
        actor=actor, limit=node_limit, service=get_resource_service(),
    )
    records_by_kb_id: dict[str, dict] = {}
    for raw in graph_records:
        record = dict(raw) if isinstance(raw, dict) else {}
        kb_id = str(record.get("kb_id") or "").strip()
        if kb_id and is_canonical_kb_id(kb_id):
            records_by_kb_id[kb_id] = record

    edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()
    degree = {kb_id: 0 for kb_id in records_by_kb_id}
    relation_counts = {field: 0 for field in _ITEM_LINK_FIELDS}
    unresolved_links = 0
    unresolved_links_by_source: dict[str, int] = {}
    for source_kb_id, record in records_by_kb_id.items():
        source_path = _valid_item_path(record.get("_source_path", ""))
        if not source_path:
            continue
        item_links = _item_links_from_text(_read_file_text(str(source_path)))
        for relation, values in item_links.items():
            for raw_target in values:
                target_kb_id = str(raw_target or "").strip()
                if target_kb_id not in records_by_kb_id:
                    unresolved_links += 1
                    unresolved_links_by_source[source_kb_id] = (
                        unresolved_links_by_source.get(source_kb_id, 0) + 1
                    )
                    continue
                edge_key = (source_kb_id, target_kb_id, relation)
                if edge_key in seen_edges:
                    continue
                seen_edges.add(edge_key)
                edges.append(
                    {
                        "source": source_kb_id,
                        "target": target_kb_id,
                        "relation": relation,
                    }
                )
                degree[source_kb_id] += 1
                if target_kb_id != source_kb_id:
                    degree[target_kb_id] += 1
                relation_counts[relation] += 1

    nodes = []
    for kb_id, record in records_by_kb_id.items():
        nodes.append(
            {
                "kb_id": kb_id,
                "title": str(record.get("title") or record.get("filename") or kb_id),
                "type": str(record.get("type") or "other"),
                "project": str(record.get("project") or ""),
                "importance": int(record.get("importance") or 0),
                "status": str(record.get("status") or ""),
                "preview": str(record.get("preview") or ""),
                "mtime": int(record.get("mtime") or 0),
                "degree": degree[kb_id],
            }
        )
    nodes.sort(
        key=lambda node: (
            -int(node.get("degree") or 0),
            -int(node.get("importance") or 0),
            str(node.get("title") or "").lower(),
        )
    )
    edges.sort(
        key=lambda edge: (
            str(edge.get("source") or ""),
            str(edge.get("target") or ""),
            str(edge.get("relation") or ""),
        )
    )
    payload = {
        "schema": "tfi.knowledge_graph.v1",
        "generated_at": int(time.time()),
        "nodes": nodes,
        "edges": edges,
        "relation_counts": relation_counts,
        "unresolved_links": unresolved_links,
        "_unresolved_links_by_source": unresolved_links_by_source,
    }
    _graph_cache_store(_KNOWLEDGE_GRAPH_CACHE, cache_key, payload, generation=generation)
    return dict(payload)


def _valid_item_path(abs_path: str) -> Path | None:
    raw = str(abs_path or "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser().resolve(strict=False)
    if not filesystem_path(path).exists() or not filesystem_path(path).is_file():
        return None
    if (
        path.suffix.lower() not in _VALID_ITEM_FILE_EXTENSIONS
        and not skill_backend._path_is_allowed(path)
    ):
        return None
    return path


def resolve_item_record(
    kb_id: str,
    *,
    active_only: bool = False,
    actor: str = "",
) -> dict:
    clean_id = str(kb_id or "").strip()
    if not is_canonical_kb_id(clean_id):
        raise ValueError("canonical kb_id required")
    from management_portal.resources.directory.registrations import is_deleted
    if is_deleted(clean_id):
        raise KeyError('knowledge item not found')

    try:
        service = get_resource_service()
        record = (
            service.get(clean_id, actor=actor)
            if actor
            else service.get(clean_id)
        )
    except KeyError:
        raise KeyError("knowledge item not found")
    if str(record.get("resource_type") or "") == "article":
        return _article_item_record(
            clean_id,
            record,
            active_only=active_only,
            actor=actor,
        )
    if "knowledge" not in set(record.get("facets") or []):
        raise KeyError("knowledge item not found")
    attrs = record.get("attributes") if isinstance(record.get("attributes"), dict) else {}
    if active_only and str(attrs.get("project_status") or "") not in {"active", "system"}:
        raise KeyError("knowledge item not found")
    path = _valid_item_path(str((record.get("source") or {}).get("path") or ""))
    if not path:
        raise KeyError("knowledge item not found")
    content_root = Path(str(attrs.get("content_root") or path.parent)).resolve(strict=False)
    if not filesystem_path(content_root).is_dir():
        content_root = path.parent
    files = _indexed_item_files(record, path, content_root)
    file_id = _file_id_for_path(str(path))
    _FILE_ID_TO_PATH[file_id] = str(path)
    out = resource_views.knowledge_item(
        clean_id,
        service=get_resource_service(),
        actor=actor,
    )
    out["files"] = files
    out["kb_id"] = clean_id
    out["file_id"] = file_id
    out["path"] = str(path)
    out["root_path"] = str(content_root)
    return out


def resolve_item_address(
    address: str,
    *,
    active_only: bool = False,
    actor: str = "",
) -> dict:
    clean_address = str(address or "").strip().strip("/")
    root_id, separator, suffix = clean_address.partition("/")
    if not is_canonical_kb_id(root_id):
        raise ValueError("canonical kb_id required")
    item = resolve_item_record(
        root_id,
        active_only=active_only,
        actor=actor,
    )
    if not separator:
        out = dict(item)
        out["address"] = root_id
        out["selected_file_id"] = str(item.get("file_id") or "")
        out["selected_path"] = str(item.get("path") or "")
        return out

    parts = suffix.split("/")
    if len(parts) < 2 or parts[0] != "file":
        raise ValueError("Knowledge nested address must use /file/<relative-path>")
    decoded_parts = [unquote(part) for part in parts[1:]]
    if any(not part or part in {".", ".."} or "\x00" in part for part in decoded_parts):
        raise ValueError("invalid Knowledge file address")
    relative_path = "/".join(decoded_parts)
    selected = next(
        (
            raw
            for raw in item.get("files") or []
            if isinstance(raw, dict)
            and str(raw.get("relative_path") or "").replace("\\", "/")
            == relative_path
        ),
        None,
    )
    if not selected:
        raise KeyError("knowledge item file not found")
    content_root = Path(str(item.get("root_path") or "")).resolve(strict=False)
    path = (content_root / relative_path).resolve(strict=False)
    try:
        path.relative_to(content_root)
    except ValueError as exc:
        raise ValueError("invalid Knowledge file address") from exc
    if str(item.get("type") or "") == "article":
        if not filesystem_path(path).is_file():
            raise KeyError("article file not found")
    elif not _valid_item_path(str(path)):
        raise KeyError("knowledge item file not found")
    selected_file_id = _file_id_for_path(str(path))
    _FILE_ID_TO_PATH[selected_file_id] = str(path)
    out = dict(item)
    out["address"] = _nested_file_address(root_id, relative_path)
    out["selected_file_id"] = selected_file_id
    out["selected_path"] = str(path)
    return out


def _knowledge_project_ids(item: dict) -> list[str]:
    """Project ownership shared by Knowledge reads and mutation results."""
    raw_project_ids = item.get("project_ids")
    project_ids = [
        str(value).strip()
        for value in (
            raw_project_ids
            if isinstance(raw_project_ids, (list, tuple, set, frozenset))
            else ()
        )
        if str(value).strip()
    ]
    project = str(item.get("project") or "").strip()
    if project and project.casefold() not in {
        value.casefold() for value in project_ids
    }:
        project_ids.append(project)
    return project_ids


def resolve_knowledge_address(address: str, *, actor: str = "") -> dict:
    item = resolve_item_address(
        address,
        active_only=False,
        actor=actor,
    )
    kb_id = str(item.get("kb_id") or "")
    resource_type = str(item.get("type") or "knowledge")
    resource_category = resource_type if resource_type in {"skill", "article", "experiment"} else "knowledge"
    selected_path = Path(str(item.get("selected_path") or ""))
    clean_address = str(item.get("address") or kb_id)
    public_item = public_item_record(item)
    record = {key: value for key, value in public_item.items() if key != "files"}
    record["project_ids"] = _knowledge_project_ids(item)
    return {
        "schema": "tfi.resource_resolution.v2",
        "address": clean_address,
        "root_id": kb_id,
        "resource_type": resource_type,
        "target_kind": "file" if clean_address != kb_id else "knowledge",
        "record": record,
        "detail": public_item,
        "content_kind": _file_kind(selected_path),
        "content_language": _file_language(selected_path),
        "filename": selected_path.name,
        "resolved_path": str(selected_path),
        "portal_url": f"/resource/{resource_category}?item={quote(kb_id, safe='')}",
        "exists": filesystem_path(selected_path).is_file(),
    }


def knowledge_resource_id_for_path(abs_path: str) -> str:
    """Return the owning Knowledge Resource ID for a primary or companion file."""
    path = _valid_item_path(abs_path)
    if not path:
        raise KeyError("knowledge item not found")

    def frontmatter_id(candidate: Path, expected_type: str = "") -> str:
        if candidate.suffix.lower() != ".md" or not filesystem_path(candidate).is_file():
            return ""
        meta, _body = _parse_front_matter(_read_file_text(str(candidate)))
        metadata = meta.get("metadata")
        skill_metadata_id = ""
        if expected_type == "skill":
            raw_skill_id = (
                metadata.get("id")
                if isinstance(metadata, dict)
                else meta.get("id")
            )
            skill_metadata_id = str(raw_skill_id or "").strip()
        resource_id = knowledge_metadata_id(meta) or skill_metadata_id
        resource_type = str(meta.get("type") or expected_type).strip()
        return (
            resource_id
            if is_canonical_kb_id(resource_id, resource_type)
            else ""
        )

    direct_id = frontmatter_id(path)
    if direct_id:
        return direct_id

    parts = path.parts
    knowledge_index = next(
        (
            index
            for index, part in enumerate(parts)
            if part.lower() == "knowledge_base"
        ),
        -1,
    )
    if knowledge_index < 0 or knowledge_index + 3 > len(parts):
        raise KeyError("knowledge item not found")

    _allowed, _folder_map, folder_to_type, _config_hash = _get_tag_config()
    folder = parts[knowledge_index + 1]
    item_type = str(folder_to_type.get(folder, folder) or "").strip().lower()
    tag_root = Path(*parts[: knowledge_index + 2])
    relative_parts = parts[knowledge_index + 2 :]
    if len(relative_parts) < 2:
        raise KeyError("knowledge item not found")
    entry_root = tag_root / relative_parts[0]

    if is_canonical_kb_id(entry_root.name, item_type):
        return entry_root.name

    if item_type == "skill":
        markdown_files = skill_backend._candidate_markdown_files(entry_root)
        primary = skill_backend._choose_primary_file(entry_root, markdown_files)
    else:
        markdown_files = [
            candidate
            for candidate in _candidate_markdown_files(entry_root)
            if candidate.parent == entry_root
        ]
        primary = _choose_primary_file(entry_root, markdown_files)
    resource_id = frontmatter_id(primary, item_type) if primary else ""
    if resource_id:
        return resource_id
    raise KeyError("knowledge item not found")


def _indexed_knowledge_resource_ids_for_path(path: Path) -> list[str]:
    """Return only indexed resources whose declared file scope contains path."""
    service = get_resource_service()
    resource_ids: list[str] = []
    seen: set[str] = set()
    for filters in ({"facets": ["knowledge"]}, {"resource_types": ["article"]}):
        offset = 0
        while True:
            payload = service.query(
                **filters,
                include_attributes=True,
                limit=5000,
                offset=offset,
            )
            records = [
                record
                for record in payload.get("resources") or []
                if isinstance(record, dict)
            ]
            for record in records:
                resource_id = str(record.get("resource_id") or "").strip()
                if (
                    resource_id
                    and resource_id not in seen
                    and _indexed_knowledge_record_owns_path(record, path)
                ):
                    seen.add(resource_id)
                    resource_ids.append(resource_id)
            offset += len(records)
            if not records or offset >= int(payload.get("total") or 0):
                break
    return resource_ids


def item_metadata_for_path(abs_path: str) -> dict:
    path = _valid_item_path(abs_path)
    if not path:
        raise KeyError("knowledge item not found")
    try:
        resource_id = knowledge_resource_id_for_path(str(path))
    except KeyError:
        resource_id = ""
    if resource_id:
        return resolve_item_record(resource_id, active_only=False)
    for resource_id in _indexed_knowledge_resource_ids_for_path(path):
        try:
            return resolve_item_record(resource_id, active_only=False)
        except (KeyError, ValueError):
            continue
    raise KeyError("knowledge item not found")


def _registered_project(project_id: str) -> dict:
    matches = [
        project
        for project in _parse_projects_yaml()
        if str(project.get("id") or "").strip() == project_id
    ]
    if not matches:
        raise KeyError(f"Project not found: {project_id}")
    if len(matches) != 1:
        raise ValueError(f"Project id is ambiguous: {project_id}")
    project = dict(matches[0])
    root = Path(str(project.get("path") or "")).expanduser().resolve(
        strict=False
    )
    if not filesystem_path(root).is_dir():
        raise FileNotFoundError(f"Project directory not found: {root}")
    project["path"] = str(root)
    return project


def _knowledge_filename_title(title: str) -> str:
    normalized = re.sub(
        r'[<>:"/\\|?*\x00-\x1f]+',
        "_",
        str(title or "").strip(),
    )
    normalized = re.sub(r"\s+", "_", normalized)
    normalized = re.sub(r"_+", "_", normalized).strip("._")
    return normalized[:120] or "Untitled"


def _knowledge_links(value: object) -> dict[str, list[str]]:
    raw = value if isinstance(value, dict) else {}
    unknown = set(raw) - {"source", "related", "supersedes", "derived_from"}
    if unknown:
        raise ValueError(
            "unsupported Knowledge link fields: "
            + ", ".join(sorted(unknown))
        )
    normalized: dict[str, list[str]] = {}
    for key in ("source", "related", "supersedes", "derived_from"):
        values = raw.get(key) or []
        if not isinstance(values, list):
            raise ValueError(f"Knowledge links.{key} must be an array")
        normalized[key] = list(dict.fromkeys(
            str(item).strip()
            for item in values
            if str(item).strip()
        ))
    return normalized


def register_item(
    item_type: str,
    kb_id: str,
    payload: dict,
    *,
    actor: str = "",
    operation_id: str = "",
) -> dict:
    """Create one canonical Markdown-backed Knowledge resource."""

    clean_type = str(item_type or "").strip()
    clean_id = str(kb_id or "").strip()
    unknown = set(payload) - {
        "project_id",
        "title",
        "body",
        "importance",
        "metaness",
        "ai_generated",
        "links",
        "status",
    }
    if unknown:
        raise ValueError(
            "unsupported Knowledge registration fields: "
            + ", ".join(sorted(unknown))
        )
    if not re.fullmatch(
        rf"{re.escape(clean_type)}_[0-9a-f]{{12}}",
        clean_id,
    ):
        raise ValueError("canonical kb_id required")
    project_id = str(payload.get("project_id") or "").strip()
    title = str(payload.get("title") or "").strip()
    if not project_id:
        raise ValueError("Knowledge project_id required")
    if not title:
        raise ValueError("Knowledge title required")
    if len(project_id) > 120:
        raise ValueError("Knowledge project_id is too long")
    if len(title) > 240:
        raise ValueError("Knowledge title is too long")
    try:
        importance = int(payload.get("importance", 5))
    except (TypeError, ValueError) as exc:
        raise ValueError("Knowledge importance must be an integer") from exc
    if not 1 <= importance <= 10:
        raise ValueError("Knowledge importance must be between 1 and 10")
    ai_generated = payload.get("ai_generated", False)
    metaness = document_metaness(payload)
    if not isinstance(ai_generated, bool):
        raise ValueError("Knowledge ai_generated must be a boolean")

    allowed_types, tag_folder_map, _folder_to_type, _config_hash = (
        _get_tag_config()
    )
    if clean_type not in allowed_types:
        raise ValueError(
            f"Knowledge type does not support Markdown registration: {clean_type}"
        )
    project = _registered_project(project_id)
    knowledge_root = Path(project["path"]) / "knowledge_base"
    tag_root = knowledge_root / (tag_folder_map.get(clean_type) or clean_type)
    created_at = date.today().isoformat()
    filename = (
        f"{created_at.replace('-', '')}__{clean_type}__"
        f"{_knowledge_filename_title(title)}__{clean_id}.md"
    )
    path = tag_root / filename
    raw_body = str(payload.get("body") or "").strip()
    if raw_body.startswith("---"):
        raise ValueError(
            "Knowledge registration body must not include YAML front matter"
        )
    if raw_body.startswith("# "):
        first_title = raw_body.splitlines()[0][2:].strip()
        if first_title != title:
            raise ValueError(
                "Knowledge body H1 must match the registration title"
            )
        body = raw_body
    else:
        body = f"# {title}\n\n{raw_body}".rstrip()
    if len(body) > _MAX_REGISTERED_ITEM_CHARS:
        raise ValueError("Knowledge body is too large")

    metadata: dict[str, object] = {
        "kb_id": clean_id,
        "type": clean_type,
        "project": project_id,
        "created_at": created_at,
        "importance": importance,
        "ai_generated": ai_generated,
        "links": _knowledge_links(payload.get("links")),
    }
    status = str(payload.get("status") or "").strip()
    if metaness is not None:
        metadata["metaness"] = metaness
    if status:
        metadata["status"] = status
    front_matter = yaml.safe_dump(
        metadata,
        allow_unicode=True,
        sort_keys=False,
    ).strip()
    document = stamp_knowledge_version(
        f"---\n{front_matter}\n---\n\n{body}\n",
        actor=actor,
        creating=True,
    )

    from management_portal.resources.directory.registrations import directory_writer, register_owned
    from management_portal.resources.creation import Creation
    from management_portal.resources.registry_store import get_registry_store
    creation = Creation(clean_id, actor=actor, payload=payload, operation_id=operation_id)
    with creation.prepare([(path, 'file'), (tag_root / clean_id, 'directory')]):
        if creation.completed:
            registration = get_registry_store().get('knowledge', clean_id)
            if registration is None:
                raise KeyError(clean_id)
            from management_common.instance.locations import located_path
            path = Path(located_path(registration['directories'][0]['path']))
            existing_text = _read_file_text(str(path))
            title = next((line[2:].strip() for line in existing_text.splitlines() if line.startswith('# ')), title)
            created = False
        else:
            if get_registry_store().get('knowledge', clean_id) is not None:
                raise FileExistsError('Knowledge identity is already registered: ' + clean_id)
            def initialize(index, stage):
                if index == 0:
                    from management_common.file.permissions import set_created_file_permissions
                    set_created_file_permissions(stage, 0o664)
                    filesystem_path(stage).write_text(document, encoding='utf-8')
            creation.publish(initialize)
            path, companion = creation.paths
            with directory_writer('knowledge') as writer, creation.registration(writer.connection):
                registration = register_owned('knowledge', clean_id, [path, companion], connection=writer.connection)
                from management_portal import permission_system
                permission_system.sync_resource({'resource_id': clean_id, 'project_ids': [project_id]},
                                                resource_type=clean_type, connection=writer.connection)
            created = True
        with _LOCK:
            _MD_CACHE.pop(str(path), None)
            _MD_CACHE.pop(os.path.abspath(str(path)), None)
            _invalidate_graph_caches()
    return {
        "kb_id": clean_id,
        "type": clean_type,
        "project": project_id,
        "title": title,
        "path": str(path),
        "created": created,
        "directory": registration['directory'],
        "project_ids": _knowledge_project_ids({"project": project_id}),
    }


class KnowledgeVersionConflict(RuntimeError):
    def __init__(self, expected_version: object, current_version: object) -> None:
        super().__init__(
            "Knowledge Resource 已被其他修改更新；请重新加载后再保存"
        )
        self.expected_version = expected_version
        self.current_version = current_version


def _require_detail_mutation(actor, instruction, root_id):
    if not permission_system.allows(actor, instruction, {"resource_id": root_id}):
        raise PermissionError(f"{instruction} permission required")


def save_detail(payload, actor, *, service, notify_index):
    address = str(payload.get("kb_id") or "").strip()
    if ("text" in payload) == ("body" in payload):
        raise ValueError("Knowledge update requires exactly one of text or body")
    if "body" in payload and not isinstance(payload["body"], str):
        raise ValueError("Knowledge body must be a string")
    if not address:
        raise ValueError("knowledge address required")
    root_id = address.partition("/")[0]
    kind = get_resource_type_registry().parse(root_id).resource_type
    changes = {"body": payload["body"]} if "body" in payload else {"text": str(payload["text"] or "")}
    if "expected_version" in payload:
        changes["expected_version"] = payload["expected_version"]

    if kind not in (*MUTABLE_RESOURCE_TYPES, "article", "experiment"):
        raise KeyError("knowledge item not found")
    _require_detail_mutation(actor, "UpdateResource", root_id)
    if kind in MUTABLE_RESOURCE_TYPES:
        try:
            receipt = service.update(root_id, {"address": address, **changes}, actor=actor)
        except ResourceVersionConflict as exc:
            raise KnowledgeVersionConflict(exc.expected_version, exc.current_version) from exc
        result = dict(receipt)
        result["kb_id"] = result.pop("resource_id")
        return result

    # Article and Experiment have other UpdateResource contracts. Their detail
    # files still use the text editor and need a file index hint after a save.
    try:
        result = service.update_detail_file(address, actor=actor, **changes)
    except ResourceVersionConflict as exc:
        raise KnowledgeVersionConflict(exc.expected_version, exc.current_version) from exc
    notify_index(path=str(result.get("path") or ""), resource_id=root_id, kind="updated", wait=True)
    return result


def _deletable_detail_type(kb_id, record):
    kind = get_resource_type_registry().parse(kb_id).resource_type
    if (kind not in MUTABLE_RESOURCE_TYPES
            or record.get("kb_id", kb_id) != kb_id
            or record.get("resource_type", kind) != kind
            or record.get("type", kind) != kind):
        raise PermissionError("This resource cannot be deleted from Knowledge detail")
    return kind


def delete_detail(kb_id, actor, *, service):
    record = resolve_item_record(kb_id, active_only=False, actor=actor)
    _deletable_detail_type(kb_id, record)
    _require_detail_mutation(actor, "UnregisterResource", kb_id)
    return {**service.unregister(kb_id, actor=actor), "kb_id": kb_id}


PLAN_FINISHED_STATUSES = ("implemented", "obsolete")


def _with_front_matter_status(text: str, status: str) -> str:
    """Set the front matter status line without touching any other metadata."""
    match = re.match(r"---\r?\n(.*?)\r?\n---(\r?\n|$)", text, re.S)
    if match is None:
        raise ValueError("Knowledge Markdown requires front matter")
    lines = match.group(1).split("\n")
    for index, line in enumerate(lines):
        if re.match(r"status:", line):
            lines[index] = f"status: {status}"
            break
    else:
        anchor = max((i for i, line in enumerate(lines)
                      if re.match(r"(ai_generated|importance|metaness):", line)), default=len(lines) - 1)
        lines.insert(anchor + 1, f"status: {status}")
    return text[:match.start(1)] + "\n".join(lines) + text[match.end(1):]


def update_item_text(
    address: str,
    text: str | None = None,
    *,
    body: str | None = None,
    status: str | None = None,
    actor: str = "",
    expected_version: object = None,
    version_recovery_change_ids: object = None,
) -> dict:
    if sum(value is not None for value in (text, body, status)) != 1:
        raise ValueError("Knowledge update requires exactly one of text, body or status")
    if status is not None and version_recovery_change_ids is not None:
        raise ValueError("Knowledge version recovery requires complete text, not status")
    if body is not None and not isinstance(body, str):
        raise ValueError("Knowledge body must be a string")
    if body is not None and version_recovery_change_ids is not None:
        raise ValueError("Knowledge version recovery requires complete text, not body")
    clean_address = str(address or "").strip()
    if not clean_address:
        raise ValueError("knowledge address required")
    record = resolve_item_address(
        clean_address,
        active_only=False,
        actor=actor,
    )
    path = Path(str(record.get("selected_path") or ""))
    selected_file_id = str(record.get("selected_file_id") or "")
    if path.suffix.lower() not in _EDITABLE_TEXT_FILE_EXTENSIONS:
        raise ValueError("text file required")
    content = str(text or "")
    if version_recovery_change_ids is not None and expected_version is None:
        raise ValueError("Knowledge version recovery requires expected_version")
    if str(record.get("type") or "") == _UNIFIED_SKILL_TYPE:
        if body is not None or status is not None:
            raise ValueError("Knowledge body or status update requires a Knowledge Markdown primary")
        if version_recovery_change_ids is not None:
            raise ValueError("Knowledge version recovery requires a Knowledge Markdown primary")
        status, result = skill_backend.save_address_text(
            str(record.get("address") or clean_address),
            content,
            actor=actor,
            expected_version=expected_version,
        )
        if status == 409:
            raise KnowledgeVersionConflict(expected_version, result.get("current_version"))
        if status != 200:
            raise ValueError(str(result.get("error") or "skill update failed"))
        with _LOCK:
            _MD_CACHE.pop(str(path), None)
            _MD_CACHE.pop(os.path.abspath(str(path)), None)
            _invalidate_graph_caches()
        return {
            "address": str(record.get("address") or clean_address),
            "kb_id": str(record.get("kb_id") or ""),
            "path": result["path"],
            "text": content,
            "mtime": int(result.get("mtime") or 0),
            "project_ids": result["project_ids"],
            "version": result["version"],
        }
    root_id = str(record.get("kb_id") or "").strip()
    primary_path = Path(str(record.get("path") or ""))
    with knowledge_identity_lock(root_id), resource_mutation_lock(primary_path.parent, root_id):
        record = resolve_item_address(
            clean_address,
            active_only=False,
            actor=actor,
        )
        path = Path(str(record.get("selected_path") or ""))
        selected_file_id = str(record.get("selected_file_id") or "")
        if path.suffix.lower() not in _EDITABLE_TEXT_FILE_EXTENSIONS:
            raise ValueError("text file required")
        primary_path = Path(str(record.get("path") or ""))
        version_path = (
            primary_path
            if primary_path.suffix.lower() == ".md"
            and str(record.get("type") or "") != "article"
            else None
        )
        previous_primary = (
            _read_file_text(str(version_path))
            if version_path is not None
            else ""
        )
        if str(record.get("type") or "") == "plan" and version_path is not None:
            if _yaml_front_matter(previous_primary).get("status") in PLAN_FINISHED_STATUSES:
                raise ValueError(
                    "Plan 已实现或已过时，不再更新；需要补充内容时另立新的 Plan")
        if status is not None:
            if str(record.get("type") or "") != "plan" or version_path is None:
                raise ValueError("Knowledge status update requires a Plan Markdown primary")
            if status not in PLAN_FINISHED_STATUSES:
                raise ValueError("Plan status must be implemented or obsolete")
            content = _with_front_matter_status(previous_primary, status)
        if expected_version is not None:
            if version_path is None:
                raise ValueError("Knowledge Resource does not expose a version token")
            current_version = knowledge_version_record(
                previous_primary,
                mtime=(
                    int(filesystem_path(version_path).stat().st_mtime)
                    if filesystem_path(version_path).exists()
                    else 0
                ),
            )
            expected_number = (
                expected_version.get("number")
                if isinstance(expected_version, dict)
                else expected_version
            )
            try:
                expected_number = int(expected_number)
            except (TypeError, ValueError) as exc:
                raise ValueError("valid Knowledge version token required") from exc
            if expected_number != int(current_version.get("number") or 0):
                raise KnowledgeVersionConflict(
                    expected_version,
                    current_version,
                )
        if version_path is not None and path.resolve() == version_path.resolve():
            if body is not None:
                content = replace_knowledge_body(previous_primary, body)
            previous_project = _yaml_front_matter(previous_primary).get("project")
            if _yaml_front_matter(content).get("project") != previous_project:
                raise ValueError("Use MoveKnowledgeItems to change Knowledge project membership")
            document_metaness(_yaml_front_matter(content))
        elif body is not None:
            raise ValueError("Knowledge body update requires a Knowledge Markdown primary")
        version_source = previous_primary
        if version_recovery_change_ids is not None:
            if version_path is None or path.resolve() != version_path.resolve():
                raise ValueError("Knowledge version recovery requires a Knowledge Markdown primary")
            if content != previous_primary:
                raise ValueError("Knowledge version recovery must preserve current complete text")
            version_source = _knowledge_version_recovery_source(
                root_id, version_path, previous_primary, version_recovery_change_ids,
            )
        stored_content = (
            stamp_knowledge_version(
                content,
                actor=actor,
                previous_text=version_source,
            )
            if version_path is not None and path.resolve() == version_path.resolve()
            else content
        )
        previous_content = _read_file_text(str(path))
        before_version = knowledge_version_record(previous_primary) if version_path is not None else {}
        _write_text_atomic(path, stored_content)
        if version_path is not None and path.resolve() != version_path.resolve():
            stamped_primary = stamp_knowledge_version(
                previous_primary,
                actor=actor,
                previous_text=previous_primary,
            )
            if stamped_primary != previous_primary:
                _write_text_atomic(version_path, stamped_primary)
        try:
            mtime = int(filesystem_path(path).stat().st_mtime)
        except OSError:
            mtime = 0
        version = (
            knowledge_version_record(
                _read_file_text(str(version_path)),
                mtime=(
                    int(filesystem_path(version_path).stat().st_mtime)
                    if version_path is not None and filesystem_path(version_path).exists()
                    else 0
                ),
            )
            if version_path is not None
            else {}
        )
        from management_portal.resources.content_changes import record_text_change

        record_text_change(
            clean_address, path, previous_content, stored_content,
            before_version=before_version, after_version=version,
            version_recovery_change_ids=version_recovery_change_ids,
        )
        if version_path is not None and path.resolve() != version_path.resolve():
            record_text_change(
                root_id, version_path, previous_primary, stamped_primary,
                before_version=before_version, after_version=version,
            )
        with _LOCK:
            _MD_CACHE.pop(str(path), None)
            _MD_CACHE.pop(os.path.abspath(str(path)), None)
            if version_path is not None:
                _MD_CACHE.pop(str(version_path), None)
                _MD_CACHE.pop(os.path.abspath(str(version_path)), None)
            _invalidate_graph_caches()
            _FILE_ID_TO_PATH[selected_file_id] = str(path)
    return {
        "address": str(record.get("address") or clean_address),
        "kb_id": str(record.get("kb_id") or ""),
        "path": str(path),
        "text": stored_content,
        "mtime": mtime,
        "version": version,
        "project_ids": _knowledge_project_ids(record),
    }


def create_item_file(kb_id: str, filename: str, text: str, *, actor: str,
                     expected_version: object) -> dict:
    """Create a text companion within the resource's already registered scope."""
    from management_portal.resources.directory.registrations import locations
    from management_portal.resources.registry_store import get_registry_store
    from management_common.instance.locations import located_path
    from management_portal.resources.content_changes import record_text_change

    if (not isinstance(filename, str) or not filename or filename.startswith(".")
            or any(char in filename for char in ("/", "\\", "\x00"))
            or Path(filename).suffix.lower() not in _EDITABLE_TEXT_FILE_EXTENSIONS):
        raise ValueError("filename must be a plain editable text filename")
    if not isinstance(text, str) or len(text) > _MAX_REGISTERED_ITEM_CHARS:
        raise ValueError("invalid companion text")
    record = resolve_item_address(kb_id, actor=actor)
    if record.get("type") in {"skill", "article", "experiment"}:
        raise ValueError("a Markdown Knowledge resource is required")
    primary = Path(record["path"])
    with knowledge_identity_lock(kb_id), resource_mutation_lock(primary.parent, kb_id):
        record = resolve_item_address(kb_id, actor=actor)
        primary = Path(record["path"])
        before = _read_file_text(str(primary))
        version = knowledge_version_record(before)
        number = expected_version.get("number") if isinstance(expected_version, dict) else expected_version
        if isinstance(number, bool) or not isinstance(number, int) or number != version["number"]:
            raise KnowledgeVersionConflict(expected_version, version)
        root = Path(record["root_path"])
        container = root / kb_id if root.parent.name == "knowledge_base" else root
        owner = get_registry_store().get("knowledge", kb_id)
        owned = {Path(located_path(item["path"])) for item in locations("knowledge", owner or {})}
        if container not in owned:
            raise ValueError("companion directory is not registered to this resource")
        for parent in (container, *container.parents):
            if parent.is_symlink():
                raise ValueError("companion path cannot contain symbolic links")
        destination = container / filename
        container.mkdir(parents=True, exist_ok=True)
        after = stamp_knowledge_version(before, actor=actor, previous_text=before)
        # Exclusive creation also refuses dangling symlinks and concurrent writers.
        with destination.open("x", encoding="utf-8") as stream:
            try:
                stream.write(text)
            except BaseException:
                destination.unlink()
                raise
        try:
            _write_text_atomic(primary, after)
        except BaseException:
            destination.unlink()
            raise
        new_version = knowledge_version_record(after)
        address = _nested_file_address(kb_id, destination.relative_to(root).as_posix())
        record_text_change(address, destination, "", text,
                           before_version=version, after_version=new_version)
        record_text_change(kb_id, primary, before, after,
                           before_version=version, after_version=new_version)
        with _LOCK:
            for path in (primary, destination):
                _MD_CACHE.pop(str(path), None)
                _MD_CACHE.pop(os.path.abspath(str(path)), None)
            _invalidate_graph_caches()
        return {"kb_id": kb_id, "path": str(primary), "address": address,
                "version": new_version, "project_ids": _knowledge_project_ids(record)}


def delete_item(kb_id: str, *, actor: str = "") -> dict:
    clean_id = str(kb_id or "").strip()
    if not is_canonical_kb_id(clean_id):
        raise ValueError("canonical kb_id required")
    record = resolve_item_record(
        clean_id,
        active_only=False,
        actor=actor,
    )
    resource_type = _deletable_detail_type(clean_id, record)
    if resource_type == _UNIFIED_SKILL_TYPE:
        status, result = skill_backend.delete_skill(clean_id, actor=actor)
        if status == 400:
            raise ValueError(str(result.get("error") or "skill delete failed"))
        if status == 403:
            raise PermissionError(str(result.get("error") or "skill delete failed"))
        if status == 404:
            raise KeyError(str(result.get("error") or "skill not found"))
        if status != 200:
            raise RuntimeError(str(result.get("error") or "skill delete failed"))
        with _LOCK:
            _MD_CACHE.clear()
            _FILE_ID_TO_PATH.clear()
            _invalidate_graph_caches()
        return {"project_ids": _knowledge_project_ids(record), **result}
    path = Path(str(record.get("path") or ""))
    if path.suffix.lower() not in _EDITABLE_TEXT_FILE_EXTENSIONS:
        raise ValueError("text file required")
    with knowledge_identity_lock(clean_id), resource_mutation_lock(path.parent, clean_id):
        record = resolve_item_record(
            clean_id,
            active_only=False,
            actor=actor,
        )
        _deletable_detail_type(clean_id, record)
        path = Path(str(record.get("path") or ""))
        if path.suffix.lower() not in _EDITABLE_TEXT_FILE_EXTENSIONS:
            raise ValueError("text file required")
        from management_portal.workbench.resource_lifecycle import finish_resource_releases
        from management_portal.resources.directory.registrations import unregister_owned
        result = unregister_owned('knowledge', clean_id, actor=actor)
        result['projection_cleanup_errors'] = finish_resource_releases([clean_id])
        with _LOCK:
            _MD_CACHE.pop(str(path), None)
            _MD_CACHE.pop(os.path.abspath(str(path)), None)
            _FILE_ID_TO_PATH.pop(str(record.get("file_id") or ""), None)
            _invalidate_graph_caches()
    return {
        "kb_id": clean_id,
        **result,
        "project_ids": _knowledge_project_ids(record),
    }
