"""Files inside a folder resource, addressed as ``<root-id>/file[/<relative-path>]``.

Providers bind their registered directory to the file namespace. Each
component is opened without following symlinks, and bytes are read from the
inode that was opened, so a path cannot be swapped between the permission
check and the read.  ``<root-id>/file`` and any directory inside it read as
the directory's direct children.
"""
from __future__ import annotations

from ..society_ports import society

import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path, PurePath
from typing import Any
from urllib.parse import urlencode

from management_common import secure_paths
from management_common.secure_paths import open_target
from management_portal.resources.office_preview import supports_pdf_preview
from ..directory.pagination import directory_key, directory_scope, paginate
from ..workspace.files import _hidden_workspace_path, hidden_workspace_name, workspace_file_kind

DIRECTORY_MEDIA_TYPE = "application/vnd.tfi.directory+json"
MAX_DIRECTORY_ENTRIES = 200


def register(service, resource_type, resolve, *, root, read_resource=None, authorize=None,
             hide=False, reference_roots=None):
    """Bind the /file namespace to this provider's registered directory.

    The root accessor stays on the resolver. Always authorize the root before
    consulting the path or the provider's additional file policy.
    """
    from ..file_references import file_reference_for

    def resolve_address(address, *, actor="", **context):
        identifier, _, suffix = address.partition("/")
        if suffix.partition("/")[0] != "file":
            return resolve(address, actor=actor, **context)
        resolved = service.resolve(identifier, actor=actor)
        if not resolved["exists"]:
            raise KeyError(identifier)
        parts = file_parts(suffix)
        directory = root(resolved)
        if not directory.is_absolute():
            raise ValueError("File reference requires a registered absolute directory")
        if authorize is not None:
            authorize(actor, identifier, directory, parts)
        result = {**resolved, "address": address}
        result.pop("resolved_path", None)
        try:
            describe(result, directory, parts, hide=hide)
        except KeyError as exc:
            raise FileNotFoundError(address) from exc
        if not result["exists"]:
            raise FileNotFoundError(address)
        reference = file_reference_for(identifier, result["relative_path"])
        if reference is not None:
            result["file_reference"] = reference
        return result

    def read(resolved, *, address, actor, max_bytes):
        if address.partition("/")[2].partition("/")[0] == "file":
            return read_content(resolved, root(resolved), max_bytes=max_bytes)
        if read_resource is None:
            raise ValueError(f"{resource_type} root has no byte content")
        return read_resource(resolved, address=address, actor=actor, max_bytes=max_bytes)

    def read_range(resolved, *, start, end, **context):
        if resolved["target_kind"] != "file":
            raise ValueError("Only a file address has a byte range")
        return read_content_range(resolved, root(resolved), start=start, end=end)

    def listing(resolved, *, cursor, limit, **context):
        return list_files(resolved, root(resolved), cursor=cursor, limit=limit)

    service.register_resolver(resource_type, resolve_address, read_content=read,
                              read_content_range=read_range, list_files=listing,
                              reference_roots=reference_roots)


def file_parts(suffix: str) -> tuple[str, ...] | None:
    """Relative path parts of a ``file`` address suffix: ``()`` for the folder itself, None for another suffix."""

    namespace, separator, relative = suffix.partition("/")
    if namespace != "file":
        return None
    if not separator or not relative:
        return ()
    from ..file_references import portable_parts

    return portable_parts(relative)


def lineage_folder(lineage_id: str) -> Path:

    return society().lineage_folder(lineage_id).resolve(strict=False)


def resident_folder(resident_id: str, record: dict[str, Any]) -> Path:
    relations = (record.get("attributes") or {}).get("relations") or []
    lineage_id = next((str(item.get("target_id") or "") for item in relations
                       if isinstance(item, dict) and item.get("kind") == "lineage"), "")
    if not lineage_id:
        raise KeyError(f"{resident_id} belongs to no Lineage")
    return lineage_folder(lineage_id) / "residents" / resident_id


def hidden(parts: tuple[str, ...]) -> bool:
    return bool(parts) and _hidden_workspace_path("/".join(parts))


def describe(result: dict[str, Any], root: PurePath, parts: tuple[str, ...], *, hide: bool) -> dict[str, Any]:
    """Add the file or directory an address names to a resolution; ``hide`` refuses the hidden paths."""

    if hide and hidden(parts):
        raise KeyError(result["address"])
    relative = "/".join(parts)
    name = parts[-1] if parts else (root.name or "/")
    result.update(target_kind="file", relative_path=relative, filename=name, title=name,
                  portal_url="/api/resources/content?" + urlencode({"address": result["address"].replace("%", "%25")}))
    if result.get("exists"):
        try:
            with open_target(root, parts) as (_fd, target):
                if stat.S_ISDIR(target.st_mode):
                    result.update(target_kind="directory", media_type=DIRECTORY_MEDIA_TYPE)
                else:
                    result["content_size"] = target.st_size
                result["content_mtime_ns"] = target.st_mtime_ns
        except FileNotFoundError:
            result["exists"] = False
    # No resolved_path: HTTP must read these bytes through the Provider, not
    # reopen a filesystem path after ResourceService's boundary checks.
    result["preview_url"] = (result["portal_url"] + "&preview=pdf"
                             if result["target_kind"] == "file" and supports_pdf_preview(name)
                             else "")
    return result


def _modified_at(info: os.stat_result) -> str:
    return datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def entry_kind(name: str, info: os.stat_result) -> str:
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    if stat.S_ISLNK(info.st_mode):
        return "symlink"
    return workspace_file_kind(name) if stat.S_ISREG(info.st_mode) else "other"


def metadata(info: os.stat_result, name: str) -> dict[str, Any]:
    """Name, preview kind, size and modification time of a file or directory."""

    directory = stat.S_ISDIR(info.st_mode)
    return {"name": name, "kind": entry_kind(name, info), "size": 0 if directory else int(info.st_size),
            "modified_at": _modified_at(info),
            # Nanosecond timestamps exceed JavaScript's exact integer range.
            "mtime_ns": str(info.st_mtime_ns)}


def _listing(fd: int, root_id: str, parts: tuple[str, ...], *, cursor=None,
             limit=MAX_DIRECTORY_ENTRIES, binding=None) -> dict[str, Any]:
    from ..file_references import file_reference_for, portable_parts

    hidden_count = 0
    parent_hidden = hidden(parts)
    prefix = "/".join(parts) + "/" if parts else ""

    def candidates():
        nonlocal hidden_count
        with secure_paths.scandir(fd) as items:
            for entry in items:
                if parent_hidden or hidden_workspace_name(entry.name):
                    hidden_count += 1
                    continue
                try:
                    portable_parts(prefix + entry.name)
                except ValueError:
                    hidden_count += 1
                    continue
                yield entry

    # scandir often knows the type without a stat. Keep the directory handle
    # open while loading full, non-following metadata for the selected page.
    page = paginate(
        candidates(), scope=(directory_scope(root_id, '/'.join(parts), binding)
                             if binding is not None else json.dumps([root_id, parts])),
        key=lambda entry: directory_key(entry.name, entry.is_dir(follow_symlinks=False)),
        cursor=cursor, limit=limit,
    )
    entries = []
    for entry in page['entries']:
        try:
            info = entry.stat(follow_symlinks=False)
        except FileNotFoundError:
            continue
        name = entry.name
        relative = prefix + name
        reference = file_reference_for(root_id, relative)
        address = f"{root_id}/file/{relative.replace('%', '%25')}"
        entries.append({**metadata(info, name), "path": relative, "address": address,
                        **({"file_reference": reference} if reference else {})})
    return {"entries": entries, "truncated": page['truncated'], "hidden_count": hidden_count,
            **({'next_cursor': page['next_cursor']} if page['next_cursor'] else {})}


def list_files(resolved: dict[str, Any], root: PurePath, *, cursor=None, limit=MAX_DIRECTORY_ENTRIES):
    if not resolved['exists']:
        raise FileNotFoundError(resolved['address'])
    parts = tuple(part for part in resolved['relative_path'].split('/') if part)
    with open_target(root, parts) as (fd, info):
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('ListResourceFiles requires a directory address')
        page = _listing(fd, resolved['root_id'], parts, cursor=cursor, limit=limit, binding=info)
    return {'entries': page['entries'], 'next_cursor': page.get('next_cursor', '')}


def read_content(resolved: dict[str, Any], root: PurePath, *, max_bytes: int = 4 * 1024 * 1024):
    if not resolved["exists"]:
        raise KeyError(resolved["address"])
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("max_bytes must be a positive integer")
    parts = tuple(part for part in resolved["relative_path"].split("/") if part)
    with open_target(root, parts) as (fd, info):
        if stat.S_ISDIR(info.st_mode):
            data = json.dumps(_listing(fd, resolved["root_id"], parts, binding=info), ensure_ascii=False).encode("utf-8")
            if len(data) > max_bytes:
                raise ValueError(f"resource exceeds {max_bytes} byte content limit")
            return data, DIRECTORY_MEDIA_TYPE, resolved
        if info.st_size > max_bytes:
            raise ValueError(f"resource exceeds {max_bytes} byte content limit")
        with os.fdopen(os.dup(fd), "rb") as stream:
            data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(f"resource exceeds {max_bytes} byte content limit")
    from ..content_payload import resolved_media_type

    return data, resolved_media_type(resolved, fallback="application/octet-stream"), resolved


def read_content_range(resolved: dict[str, Any], root: PurePath, *, start: int, end: int):
    if not resolved["exists"]:
        raise KeyError(resolved["address"])
    if resolved["target_kind"] != "file":
        raise ValueError("Only a file address has a byte range")
    if type(start) is not int or type(end) is not int or start < 0 or end < start:
        raise ValueError("content range requires non-negative inclusive start and end")
    with open_target(root, tuple(resolved["relative_path"].split("/"))) as (fd, info):
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Only a file address has a byte range")
        # A prefix of an empty file is empty, including after a concurrent truncate.
        if start > 0 and start >= info.st_size:
            raise ValueError("content range starts beyond the resource")
        remaining = min(end, info.st_size - 1) - start + 1
        os.lseek(fd, start, os.SEEK_SET)
        chunks = []
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1024 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    from ..content_payload import resolved_media_type

    current = {**resolved, "content_size": info.st_size, "content_mtime_ns": info.st_mtime_ns}
    return b"".join(chunks), resolved_media_type(resolved, fallback="application/octet-stream"), current
