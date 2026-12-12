"""Addresses and bytes of indexed resources: a record's own file, or a file under its content root.

Knowledge, indexed records and the Lineage, Resident and Family providers
resolve and read through these; the Repo and Article backends add their own
kinds on top (``git_file`` in ``resource_identity_backend``, ``article_section``
in ``article_sections``).
"""
from __future__ import annotations

import mimetypes
import os
from pathlib import Path
from typing import Any

from management_common.text_values import stripped_text
from management_common.filesystem_paths import filesystem_path
from .deleted_identity_boundary import deleted_resource_keys
from .discovery_store import KINDS as DISCOVERY_KINDS
from .address import contained_file_path


def resolve_indexed_resource_address(
    clean_address: str,
    *,
    actor: str = "",
    resource_service: Any,
) -> dict[str, Any]:
    root_id, separator, suffix = clean_address.partition("/")
    record = resource_service.get(root_id, actor=actor)
    if "knowledge" in set(record.get("facets") or []):
        from knowledge_board_lan import knowledge_backend

        return knowledge_backend.resolve_knowledge_address(clean_address, actor=actor)
    source = record.get("source") if isinstance(record.get("source"), dict) else {}
    attributes = record.get("attributes") if isinstance(record.get("attributes"), dict) else {}
    # Collaboration reads already filter retired IDs, including legacy index rows.
    if record["resource_type"] not in DISCOVERY_KINDS and deleted_resource_keys([(record["resource_type"], root_id)]):
        raise KeyError(root_id)
    path = stripped_text(source.get("path"))
    source_path = Path(path).expanduser().resolve(strict=False) if path else None
    result: dict[str, Any] = {
        "schema": "tfi.resource_resolution",
        "address": clean_address,
        "root_id": root_id,
        "resource_type": stripped_text(record.get("resource_type")),
        "target_kind": stripped_text(record.get("resource_type")) or "resource",
        "record": record,
        "portal_url": stripped_text(record.get("url")),
        "resolved_path": str(source_path) if source_path is not None else "",
        "exists": filesystem_path(source_path).exists() if source_path is not None else True,
    }
    if not separator:
        return result

    parts = suffix.split("/")
    if len(parts) < 2 or parts[0] != "file":
        raise ValueError(f"unsupported nested resource address: {clean_address}")
    raw_root = stripped_text(attributes.get("content_root"))
    if not raw_root:
        raise ValueError(f"resource does not expose nested files: {root_id}")
    content_root = Path(raw_root).expanduser().resolve(strict=False)
    relative_path, target = contained_file_path(content_root, parts[1:])
    result.update(
        {
            "target_kind": "file",
            "relative_path": relative_path,
            "resolved_path": str(target),
            "exists": filesystem_path(target).is_file(),
        }
    )
    return result


def read_resolved_resource_content(
    resolved: dict[str, Any],
    *,
    address: str = "",
    actor: str = "",
    max_bytes: int = 4 * 1024 * 1024,
) -> tuple[bytes, str, dict[str, Any]]:
    """The bytes of a resolved file: the target file, or the record's own file."""
    kind = resolved["target_kind"]
    resolved_path = stripped_text(resolved.get("resolved_path"))
    if kind == "file" or (resolved_path and filesystem_path(resolved_path).is_file()):
        path = Path(resolved_path)
        if not filesystem_path(path).is_file():
            raise FileNotFoundError(path)
        with filesystem_path(path).open('rb') as stream:
            metadata = os.fstat(stream.fileno())
            if metadata.st_size > max_bytes:
                raise ValueError(f"resource exceeds {max_bytes} byte content limit")
            data = stream.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError(f"resource exceeds {max_bytes} byte content limit")
        content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if content_type == "application/x-tex":
            content_type = "text/x-tex"
        return data, content_type, {**resolved, 'filename': path.name,
                                    'content_size': len(data), 'content_mtime_ns': metadata.st_mtime_ns}
    raise ValueError(f"{resolved.get('resource_type') or 'resource'} root has no byte content")



def read_knowledge_range(resolved, *, start, end, **_context):
    path = filesystem_path(resolved["resolved_path"])
    with path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        stream.seek(start)
        data = stream.read(min(end + 1, stat.st_size) - start) if start < stat.st_size else b""
    media_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return data, media_type, {**resolved, "content_size": stat.st_size, "content_mtime_ns": stat.st_mtime_ns}
