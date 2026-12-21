from __future__ import annotations

import json
import mimetypes
from typing import Any, Iterable
from urllib.parse import quote


from management_portal.resource_pages import KNOWLEDGE_DETAILS
from management_portal.resources import get_resource_service
from management_portal.resources.portal import KNOWLEDGE_ENTRY_TYPES
from management_common.text_values import stripped_text

from .access import current_indexed_record


# The unfiltered knowledge index also serves specialized editors.
_KNOWLEDGE_TYPES = KNOWLEDGE_ENTRY_TYPES.union(KNOWLEDGE_DETAILS)


def _json_value(value: object) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False))


def _query_all(service: Any, **kwargs: Any) -> dict[str, Any]:
    """Every record a query matches, read page by page.

    A ResourceService query returns at most 5,000 records per call; a single
    call silently cut a list at that size (the Paper Library had 4,055
    papers). The first page's metadata is kept and ``resources`` holds all
    pages, each record once even if the index changed between pages.
    """
    payload: dict[str, Any] = {}
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    offset = 0
    while True:
        page = service.query(**kwargs, limit=5000, offset=offset)
        if not payload:
            payload = dict(page)
        page_records = [
            record
            for record in page.get("resources") or []
            if isinstance(record, dict)
        ]
        for record in page_records:
            resource_id = stripped_text(record.get("resource_id"))
            if resource_id and resource_id in seen:
                continue
            seen.add(resource_id)
            records.append(record)
        offset += len(page_records)
        if not page_records or offset >= int(page.get("total") or 0):
            break
    payload["resources"] = records
    return payload


def _knowledge_item(record: dict[str, Any]) -> dict[str, Any]:
    attrs = (
        record.get("attributes")
        if isinstance(record.get("attributes"), dict)
        else {}
    )
    resource_id = stripped_text(record.get("resource_id"))
    project_ids = list(attrs.get("project_ids") or [])
    item = {
        "kb_id": resource_id,
        "resource_type": stripped_text(record.get("resource_type")),
        "title": stripped_text(record.get("title")),
        "preview": stripped_text(record.get("summary")),
        "project": stripped_text(project_ids[0]) if project_ids else "",
    }
    for key in (
        "type",
        "created_at",
        "version",
        "status",
        "importance",
        "ai_generated",
        "filename",
        "mtime",
        "file_count",
        "source",
        "source_label",
        "read_scope",
        "label",
        "kind",
    ):
        if key in attrs:
            item[key] = _json_value(attrs[key])
    return item


def _knowledge_sort_key(record: dict[str, Any]) -> tuple:
    attrs = record.get("attributes") or {}
    return (
        int(attrs.get("importance") or 0),
        stripped_text(attrs.get("created_at")),
        int(attrs.get("mtime") or 0),
    )


def knowledge_query(*, actor: str, service: Any = None, excluded_types: Iterable[str] = ()) -> dict[str, Any]:
    """Complete caller-visible Knowledge query, retaining index metadata.

    Index pages, global graphs and rooted item graphs share this pagination
    boundary. A query page limit must not become a graph's link lookup limit.
    """
    # Readiness is checked by type before facet filtering. An empty type
    # filter means all resources, so don't send one for an empty selection.
    kinds = _KNOWLEDGE_TYPES.difference(excluded_types)
    if not kinds:
        return {"resources": [], "total": 0}
    service = service or get_resource_service()
    return _query_all(service, resource_types=sorted(kinds), facets=["knowledge"],
                      actor=str(actor or ""), include_attributes=True)


def knowledge_graph_records(*, actor: str, limit: int, service: Any = None) -> list[dict]:
    """Graph nodes and their source paths from one complete caller-visible query.

    The graph uses the same importance order as the Knowledge index. Read all
    index pages before selecting nodes: later pages can contain higher-priority
    items. Source paths are internal inputs to graph construction, not UI fields.
    """
    payload = knowledge_query(actor=actor, service=service)
    records = sorted(payload.get("resources") or [], key=_knowledge_sort_key, reverse=True)
    return [
        {**_knowledge_item(record), "_source_path": str((record.get("source") or {}).get("path") or "")}
        for record in records[:limit]
    ]


def knowledge_index(
    *,
    active_only: bool = True,
    semantic_search_id: str = "",
    offset: int = 0,
    limit: int | None = None,
    refresh: bool = False,
    wait_seconds: float = 0,
    excluded_resource_types: Iterable[str] = (),
    actor: str = "",
    service: Any = None,
) -> dict[str, Any]:
    service = service or get_resource_service()
    semantic_id = stripped_text(semantic_search_id)
    semantic_view = None
    if semantic_id:
        semantic_view = service.catalog_search(
            "GetKnowledgeIndex", {"semantic": semantic_id}, actor=actor,
        )
    excluded_types = {
        stripped_text(value)
        for value in excluded_resource_types
        if stripped_text(value)
    }
    refresh_adapters = ["project_knowledge"]
    if "skill" not in excluded_types:
        refresh_adapters.append("skill")
    if refresh:
        service.refresh(
            adapters=refresh_adapters,
            wait=bool(wait_seconds),
            timeout=wait_seconds or 180,
        )
    payload = knowledge_query(actor=actor, service=service, excluded_types=excluded_types)
    records = list(payload.get("resources") or [])
    if active_only:
        records = [
            record
            for record in records
            if stripped_text((record.get("attributes") or {}).get("project_status"))
            in {"active", "system"}
        ]
    records.sort(key=_knowledge_sort_key, reverse=True)
    items = [_knowledge_item(record) for record in records]
    semantic_summary = None
    if semantic_view:
        semantic_summary = semantic_view["summary"]
        if semantic_summary:
            results = semantic_view["result_map"]
            items = [
                {
                    **item,
                    "semantic_rank": int(results[item["kb_id"]].get("rank") or 0),
                    "semantic_score": int(results[item["kb_id"]].get("score") or 0),
                    "semantic_reason": stripped_text(
                        results[item["kb_id"]].get("reason")
                    ),
                }
                for item in items
                if item["kb_id"] in results
            ]
            items.sort(
                key=lambda item: (
                    int(item.get("semantic_rank") or 10_000),
                    stripped_text(item.get("title")),
                )
            )
    state = service.projection_state("project_knowledge")
    visible_project_ids = {
        stripped_text((record.get("attributes") or {}).get("project_ids", [""])[0])
        for record in records
        if (record.get("attributes") or {}).get("project_ids")
    }
    projects = [
        dict(item)
        for item in state.get("projects") or []
        if isinstance(item, dict)
        and (
            not actor
            or stripped_text(item.get("id")) in visible_project_ids
        )
    ]
    if "skill" not in excluded_types:
        skill_state = service.projection_state("skill")
        known_projects = {stripped_text(item.get("id")) for item in projects}
        projects.extend(
            dict(item)
            for item in skill_state.get("projects") or []
            if isinstance(item, dict)
            and stripped_text(item.get("id")) not in known_projects
        )
    allowed_types = list(state.get("allowed_types") or [])
    if "skill" not in allowed_types:
        allowed_types.append("skill")
    if excluded_types:
        allowed_types = [
            resource_type
            for resource_type in allowed_types
            if resource_type not in excluded_types
        ]
    total = len(items)
    safe_offset = max(0, int(offset or 0))
    safe_limit = total if limit is None else max(1, int(limit))
    page_items = items[safe_offset : safe_offset + safe_limit]
    status = service.status()
    return {
        "generated_at": payload.get("index_updated_at"),
        "allowed_types": allowed_types,
        "projects": projects,
        "items": page_items,
        "semantic_search": semantic_summary,
        "refresh": {
            "running": bool(
                set(refresh_adapters)
                & set(status.get("running_adapters") or [])
            ),
        },
        "page": {
            "offset": safe_offset,
            "limit": safe_limit,
            "count": len(page_items),
            "total": total,
            "next_offset": safe_offset + len(page_items),
            "has_more": safe_offset + len(page_items) < total,
        },
    }


def knowledge_item(
    resource_id: str,
    *,
    service: Any = None,
    actor: str = "",
) -> dict[str, Any]:
    resource_service = service or get_resource_service()
    # The address resolver has already checked the row supplying the file path.
    # Build the public fields from that same version, without a second index read.
    record = current_indexed_record(resource_service, actor, resource_id)
    if record is None:
        record = resource_service.get(resource_id, actor=actor) if actor else resource_service.get(resource_id)
    if "knowledge" not in set(record.get("facets") or []):
        raise KeyError(resource_id)
    return _knowledge_item(record)


def knowledge_detail(
    address: str,
    *,
    service: Any = None,
    actor: str = "",
) -> dict[str, Any]:
    """Project authorized Resource content into the Knowledge document view."""
    clean_address = stripped_text(address).strip("/")
    if not clean_address:
        raise ValueError("knowledge address required")
    resource_service = service or get_resource_service()
    resolved = resource_service.resolve(clean_address, actor=stripped_text(actor))
    detail = resolved.get("detail")
    if not isinstance(detail, dict):
        raise KeyError("knowledge item not found")
    kind = stripped_text(resolved.get("content_kind")) or "binary"
    content_type = mimetypes.guess_type(stripped_text(resolved.get("filename")))[0] or "application/octet-stream"
    data = b""
    if kind in {"markdown", "text", "code"}:
        data, content_type, resolved = resource_service.read_content(
            clean_address, actor=stripped_text(actor),
        )
    content_url = "/api/resources/content?address=" + quote(
        stripped_text(resolved.get("address")) or clean_address, safe="",
    )
    from management_common.knowledge.resource_types import MARKDOWN_REGISTERABLE_RESOURCE_TYPES
    from management_portal import permission_system
    root_id = clean_address.partition("/")[0]
    can_edit = root_id.partition("_")[0] in MARKDOWN_REGISTERABLE_RESOURCE_TYPES and root_id in permission_system.permitted_ids(
        stripped_text(actor), "UpdateKnowledgeFileName", "resource_id", [root_id],
    )
    return {
        **_json_value(detail),
        "can_edit": can_edit,
        "address": stripped_text(resolved.get("address")) or clean_address,
        "path": stripped_text(resolved.get("resolved_path")),
        "filename": stripped_text(resolved.get("filename")),
        "kind": kind,
        "language": stripped_text(resolved.get("content_language")),
        "media_type": content_type,
        "text": data.decode("utf-8", errors="replace") if kind in {"markdown", "text", "code"} else "",
        "raw_url": content_url if kind in {"image", "video", "audio", "pdf"} else "",
        "download_url": content_url + "&download=1",
    }







def paper_records(*, actor: str = "", service: Any = None) -> list[dict[str, Any]]:
    payload = _query_all(
        service or get_resource_service(),
        resource_types=["paper"],
        actor=str(actor or ""),
        include_attributes=True,
    )
    papers = []
    for record in payload.get("resources") or []:
        attributes = dict(record.get("attributes") or {})
        attributes["id"] = record["resource_id"]
        attributes["title"] = record["title"]
        attributes["abstract"] = (
            record.get("summary")
            or attributes.get("abstract")
            or ""
        )
        papers.append(attributes)
    return papers


def filter_resource_graph(payload: dict, actor: str, service) -> dict:
    def node_resource_id(node: dict) -> str:
        return str(
            node.get("resource_id")
            or node.get("kb_id")
            or node.get("id")
            or ""
        ).strip()

    raw_nodes = [
        dict(node)
        for node in payload.get("nodes") or []
        if isinstance(node, dict)
    ]
    target_ids = {node_resource_id(node) for node in raw_nodes}
    target_ids.discard("")

    readable_ids: set[str] = set()
    offset = 0
    page_size = 5000
    while target_ids - readable_ids:
        page = service.query(
            resource_types=sorted(_KNOWLEDGE_TYPES),
            facets=["knowledge"],
            actor=str(actor or ""),
            limit=page_size,
            offset=offset,
            include_attributes=False,
        )
        resources = [
            item
            for item in page.get("resources") or []
            if isinstance(item, dict)
        ]
        readable_ids.update(
            resource_id
            for item in resources
            if (
                resource_id := str(item.get("resource_id") or "").strip()
            ) in target_ids
        )
        if not resources:
            break
        offset += len(resources)
        try:
            total = int(page.get("total"))
        except (TypeError, ValueError):
            total = offset
        if offset >= total:
            break

    graph = dict(payload)
    nodes = [
        node
        for node in raw_nodes
        if node_resource_id(node) in readable_ids
    ]
    node_ids = {node_resource_id(node) for node in nodes}
    edges = [
        dict(edge)
        for edge in payload.get("edges") or []
        if isinstance(edge, dict)
        and str(edge.get("source") or "") in node_ids
        and str(edge.get("target") or "") in node_ids
    ]
    if any("degree" in node for node in nodes):
        degree = {resource_id: 0 for resource_id in node_ids}
        for edge in edges:
            source = str(edge.get("source") or "")
            target = str(edge.get("target") or "")
            degree[source] += 1
            if target != source:
                degree[target] += 1
        for node in nodes:
            node["degree"] = degree[node_resource_id(node)]
        nodes.sort(
            key=lambda node: (
                -int(node.get("degree") or 0),
                -int(node.get("importance") or 0),
                str(node.get("title") or "").lower(),
            )
        )
    graph["nodes"] = nodes
    graph["edges"] = edges
    if "relation_counts" in graph:
        counts: dict[str, int] = {}
        for edge in edges:
            relation = str(edge.get("relation") or "")
            if relation:
                counts[relation] = counts.get(relation, 0) + 1
        graph["relation_counts"] = counts
    unresolved_by_source = graph.pop("_unresolved_links_by_source", None)
    if isinstance(unresolved_by_source, dict):
        unresolved_links = 0
        for resource_id in node_ids:
            try:
                unresolved_links += max(
                    0,
                    int(unresolved_by_source.get(resource_id) or 0),
                )
            except (TypeError, ValueError):
                continue
        graph["unresolved_links"] = unresolved_links
    elif len(nodes) != len(raw_nodes) and "unresolved_links" in graph:
        graph["unresolved_links"] = 0
    return graph
