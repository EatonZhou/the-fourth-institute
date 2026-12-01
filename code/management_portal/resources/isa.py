"""ResourceService instruction handlers and its kernel.

ResourceService owns the resource instructions (decision_ad3e21094f14), the
Project instructions of the organization category and the credential and
permission queries of the permission category (decision_22227d0ad075).
"""
from __future__ import annotations

from copy import deepcopy

import contextvars
import hashlib
import json
import os
import secrets
import stat
from functools import wraps
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from management_common.clock import utc_now as _now
from management_common import secure_paths
from management_common.upload.layout import new_payload_metadata, payload_parts, payload_parent
from management_common.file.lock import lock_stream

from management_portal.hatg.contracts import InstructionError, invalid, not_found
from management_portal.hatg.declarations import cursor_offset, offset_cursor, page_arguments
from management_portal.hatg.kernel import InstructionKernel, Invocation, OwnerBinding
from management_portal.hatg.maintenance import recover_projections

from .society_ports import society


UPLOAD_TTL_SECONDS = 24 * 60 * 60
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
MAX_WORKSPACE_TEXT_BYTES = 8 * 1024 * 1024
POST_IMAGE_MAX_BYTES = 12 * 1024 * 1024
POST_IMAGE_MAX_PIXELS = 40_000_000


def _service():
    from .runtime import get_resource_service

    return get_resource_service()


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


# -- resources ---------------------------------------------------------------------



def search_resources(inv: Invocation) -> dict[str, Any]:
    offset = cursor_offset(inv.argument("cursor"))
    query: dict[str, Any] = {"actor": inv.caller, "limit": inv.argument("limit") or 50,
                             "offset": offset, "include_attributes": True}
    if inv.argument("q"):
        query["q"] = inv.argument("q")
    todo = inv.argument("resource_type") == "mailbox_todo"
    if inv.argument("user_id") is not None:
        if not todo:
            raise invalid("user_id 仅用于 mailbox_todo 搜索")
        query["user_id"] = inv.argument("user_id")
    if todo and not inv.argument("user_id"):
        raise invalid("mailbox_todo 搜索必须指定 user_id")
    for name, field in (("resource_type", "resource_types"), ("project_id", "projects"), ("status", "statuses")):
        if inv.argument(name):
            query[field] = [inv.argument(name)]
    result = _service().query(**query)
    if todo:
        return {"items": result.get("resources") or [], "total": int(result.get("total") or 0),
                "pending_count": int(result.get("pending_count") or 0), "next_cursor": result.get("next_cursor")}
    items = []
    for item in result.get("resources") or []:
        summary = {
            key: item.get(key)
            for key in ("resource_id", "resource_type", "title", "summary", "project", "url", "status", "updated_at")
            if key in item
        }
        attributes = item.get("attributes") or {}
        if item.get("resource_type") == "tool" and attributes.get("mount_type") in {"builtin", "mcp"}:
            summary["mount_type"] = attributes["mount_type"]
        projects = attributes.get("project_ids") or []
        summary.setdefault("project", projects[0] if len(projects) == 1 else projects)
        if "status" in attributes:
            summary.setdefault("status", attributes["status"])
        items.append(summary)
    resources = result.get("resources") or []
    total = int(result.get("total") or len(items))
    page: dict[str, Any] = {"items": items, "total": total}
    if resources and offset + len(resources) < total:
        page["next_cursor"] = offset_cursor(offset + len(resources))
    return page


def _file_read_errors(handler):
    @wraps(handler)
    def wrapped(inv):
        try:
            return handler(inv)
        except FileNotFoundError as exc:
            raise not_found(str(exc), reason="file_not_found") from exc
        except KeyError as exc:
            raise not_found(str(exc), reason="object_not_found") from exc
    return wrapped


@_file_read_errors
def resolve_resource(inv: Invocation) -> dict[str, Any]:
    resolved = _service().resolve(inv.argument("address"), actor=inv.caller)
    if resolved.get("exists") is False:
        raise not_found(f"资源地址不存在：{inv.argument('address')}")
    record = resolved.get("record") if isinstance(resolved.get("record"), dict) else {}
    operations = ["read"] if resolved.get("domain") == "upload" else ["read", "update", "manage"]
    target = {key: value for key, value in resolved.items() if key not in {"record"}}
    return {"resource": record, "target": target, "operations": operations}


from .service_mutations import resource_version as _resource_version


@_file_read_errors
def list_resource_files(inv: Invocation) -> dict[str, Any]:
    return _service().list_files(inv.argument('address'), actor=inv.caller,
                                 cursor=inv.argument('cursor'), limit=inv.argument('limit', 200))


@_file_read_errors
def read_resource(inv: Invocation) -> dict[str, Any]:
    import base64

    address = inv.argument("address")
    limit = int(inv.argument("max_bytes") or 4 * 1024 * 1024)
    from .upload_files import file_reference

    upload = file_reference(address) is not None
    parsed = None if upload else _service().parse_address(address)
    file_address = upload or (bool(parsed.suffix) and parsed.suffix[0] == "file")
    if not file_address and (inv.argument("meta_only") or inv.argument("preview")):
        raise invalid("meta_only 与 preview 只用于资源文件地址或上传文件引用")
    if file_address and (inv.argument("meta_only") or inv.argument("preview")):
        return _read_file_summary(address, inv.caller, limit, meta_only=bool(inv.argument("meta_only")))
    try:
        data, content_type, resolved = _service().read_content(address, actor=inv.caller, max_bytes=limit)
    except ValueError as exc:
        if "limit" not in str(exc):
            raise
        return _oversized_read(address, inv.caller)
    if resolved.get("target_kind") == "directory":
        return _directory_result(data, resolved)
    version = _resource_version(resolved.get("record") or {}) if parsed is not None and not parsed.suffix else ""
    result: dict[str, Any] = {
        "content_type": str(content_type or "application/octet-stream"),
        "version": version or hashlib.sha256(data).hexdigest(),
        "size": len(data),
        **({**_file_metadata(resolved), **_save_allows(resolved, inv.caller)}
           if resolved.get("target_kind") == "file" and file_address else {}),
    }
    try:
        result["text"] = data.decode("utf-8")
    except UnicodeDecodeError:
        result["base64"] = base64.b64encode(data).decode("ascii")
    return result


# -- files inside folder resources (decision_ad3e21094f14) -----------------------------

_PREVIEW_BINARY_KINDS = frozenset({"binary", "image", "pdf"})


def _file_metadata(resolved: dict[str, Any]) -> dict[str, Any]:
    """Name, preview kind and modification time of the file a resolution names, and its Portal content address."""
    from .workspace.files import workspace_file_kind

    mtime_ns = int(resolved.get("content_mtime_ns") or 0)
    name = str(resolved.get("filename") or "")
    return {
        "name": name, "kind": workspace_file_kind(name),
        **({"file_reference": resolved["file_reference"]} if resolved.get("file_reference") else {}),
        "modified_at": _iso(datetime.fromtimestamp(mtime_ns / 1e9, timezone.utc)),
        # Nanosecond timestamps exceed JavaScript's exact integer range.
        "mtime_ns": str(mtime_ns),
        "content_url": str(resolved.get("portal_url") or ""),
        "preview_url": str(resolved.get("preview_url") or ""),
    }


def _save_allows(resolved: dict[str, Any], caller: str) -> dict[str, Any]:
    """``allows.UpdateWorkspaceFile`` of a Workspace file, for the save button that runs it on this address."""
    if resolved.get("resource_type") != "workspace":
        return {}

    root = str(((resolved.get("record") or {}).get("attributes") or {}).get("path") or "")
    native_root = Path(root)
    relative = str(resolved.get("relative_path") or "")
    path = str(native_root.joinpath(*relative.split("/"))) if native_root.is_absolute() else ""
    return {"allows": {"UpdateWorkspaceFile": society().workspace_reaches(caller, str(resolved.get("root_id") or ""), write=True, path=path)}}


def _directory_result(data: bytes, resolved: dict[str, Any]) -> dict[str, Any]:
    from .providers.folder_files import DIRECTORY_MEDIA_TYPE

    listing = json.loads(data)
    mtime_ns = int(resolved.get("content_mtime_ns") or 0)
    return {
        "content_type": DIRECTORY_MEDIA_TYPE, "version": hashlib.sha256(data).hexdigest(), "size": len(data),
        **({"file_reference": resolved["file_reference"]} if resolved.get("file_reference") else {}),
        "name": str(resolved.get("filename") or ""), "kind": "directory",
        "modified_at": _iso(datetime.fromtimestamp(mtime_ns / 1e9, timezone.utc)),
        "entries": listing["entries"], "truncated": listing["truncated"], "hidden_count": listing["hidden_count"],
        **({'next_cursor': listing['next_cursor']} if listing.get('next_cursor') else {}),
    }


def _read_file_summary(address: str, caller: str, limit: int, *, meta_only: bool) -> dict[str, Any]:
    """A file's metadata, or a bounded text preview of it; a directory reads as its children."""
    from management_portal.resources.content_payload import resolved_media_type

    service = _service()
    resolved = service.resolve(address, actor=caller)
    if not resolved.get("exists"):
        raise not_found(f"资源地址不存在：{address}")
    if resolved.get("target_kind") == "directory":
        data, _content_type, current = service.read_content(address, actor=caller)
        return _directory_result(data, {**resolved, **current})
    size = int(resolved.get("content_size") or 0)
    result: dict[str, Any] = {
        "content_type": resolved_media_type(resolved, fallback="application/octet-stream"), "size": size,
        **_file_metadata(resolved), **_save_allows(resolved, caller),
    }
    if meta_only:
        return result
    result["truncated"] = size > limit
    result["binary"] = result["kind"] in _PREVIEW_BINARY_KINDS
    data = b""
    if size and not result["binary"]:
        data, _content_type, current = service.read_content_range(address, start=0, end=min(size, limit) - 1, actor=caller)
        if current.get("content_mtime_ns") != resolved.get("content_mtime_ns"):
            result.update(_file_metadata(current), size=int(current.get("content_size") or 0))
            result["truncated"] = result["size"] > limit
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        # A cut through the last character is still text.
        text = data[:exc.start].decode("utf-8") if result["truncated"] and exc.start >= len(data) - 3 else None
    if text is None or "\x00" in text[:2048]:
        result["binary"], text = True, ""
    result["text"] = text
    result["version"] = hashlib.sha256(data).hexdigest() if not result["truncated"] and not result["binary"] else ""
    if not result["version"]:
        result.pop("version")
    return result


def get_resource_type(inv: Invocation) -> dict[str, Any]:
    return _resource_type_details(inv.argument("resource_type"))


def _resource_type_details(resource_type: str, *, row=None, counts=None, capabilities=None) -> dict[str, Any]:
    service = _service()
    row = row if row is not None else service.resource_types.get(resource_type)
    if capabilities is None:
        capabilities = service.capabilities(resource_type) if row['installed'] else {}
    if counts is None:
        counts = service._index().type_counts()
    return {
        **row,
        "declaration": service.resource_types.identity.declaration(resource_type),
        "instance_count": counts.get(resource_type, 0),
        "registerable": bool(capabilities.get("registerable")),
        "updatable": bool(capabilities.get("updatable")),
        "unregisterable": bool(capabilities.get("unregisterable")),
        "contracts": deepcopy(capabilities.get("contracts", {})),
    }


def list_resource_types(inv: Invocation) -> dict[str, Any]:
    service = _service()
    counts = service._index().type_counts()
    rows = service.resource_types.all()
    capabilities = service.capabilities_many(kind for kind, row in rows.items() if row['installed'])
    return {"types": [_resource_type_details(kind, row=row, counts=counts, capabilities=capabilities.get(kind, {}))
                      for kind, row in rows.items()],
            "registry": service.resource_types.identity.metadata}


def set_resource_type_enabled(inv: Invocation) -> dict[str, Any]:
    service = _service()
    kind = inv.argument('resource_type')
    expected = inv.expected_version_for(kind)
    with _registry_errors():
        result = service.resource_types.update(kind, inv.argument('enabled'),
                                               expected_version=expected, actor=inv.caller)
    if result['enabled']:
        index = service._index()
        targets = index._target_adapters((kind,))
        if targets:
            index.adapter_layer.request_refresh(targets, force=True, resource_type=kind)
    return result


# Updates and unregisters still wait for their queued index refresh.
INDEX_WAIT = {"wait_for_index": True, "index_timeout": 60}


@contextmanager
def _registry_errors() -> Iterator[None]:
    """Keep the reason a registry change was refused in the instruction error."""

    from .errors import GitCheckoutRequired, ResourceVersionConflict
    from .resource_types import ResourceTypeError

    try:
        yield
    except ResourceTypeError as exc:
        raise InstructionError(exc.code, str(exc), details=exc.details) from exc
    except GitCheckoutRequired as exc:
        raise InstructionError("instruction.conflict", str(exc), details={
            "reason": "git_checkout_required", "path": exc.path, "can_initialize_git": True,
            "hint": "目录还不是 Git 仓库；在 fields 中加入 initialize_git: true 后重试即可初始化",
        }) from exc
    except ResourceVersionConflict as exc:
        raise InstructionError("instruction.version_conflict", str(exc), details={
            "expected_version": exc.expected_version, "current_version": exc.current_version,
        }) from exc


def _register_resource(resource_type: str, fields: dict[str, Any], actor: str, *, operation_id: str = '') -> dict[str, Any]:
    with _registry_errors():
        record = _service().register(resource_type, fields, actor=actor, operation_id=operation_id)
    if resource_type == "project":
        from management_common.projection_receipts import project_committed
        from management_portal.resources import project_registry

        project_id = str(record["resource_id"])
        project_committed({
            "projection": "project.principal", "project_id": project_id,
            "committed_revision": project_registry.revision(),
        }, lambda: society().provision_project_principal(project_id, actor))
    return record


def register_resource(inv: Invocation) -> dict[str, Any]:
    record = _register_resource(
        inv.argument("resource_type"), dict(inv.argument("fields") or {}), inv.caller,
        operation_id=('RegisterResource:' + inv.idempotency_key) if getattr(inv, 'idempotency_key', '') else getattr(inv, 'instruction_id', ''),
    )
    return {"resource_id": str(record.get("resource_id") or ""), "resource": record}


def update_resource(inv: Invocation) -> dict[str, Any]:
    from management_common.resource.identity import get_resource_type_registry
    from .providers.knowledge import MUTABLE_RESOURCE_TYPES

    changes = dict(inv.argument("changes") or {})
    token = inv.expected_version_for(inv.argument("resource_id"))
    if token is None:
        token = changes.get("expected_version")
    if token is not None:
        try:
            resource_type = get_resource_type_registry().parse(inv.argument("resource_id")).resource_type
        except ValueError as exc:
            raise invalid(str(exc)) from exc
        if resource_type not in MUTABLE_RESOURCE_TYPES and resource_type not in {"workspace", "knowledge_tags", "mailbox_todo", "tool"}:
            raise invalid(f"{resource_type} 的 UpdateResource 不支持 expected_version")
        changes["expected_version"] = token
    with _registry_errors():
        record = _service().update(inv.argument("resource_id"), changes, actor=inv.caller, **INDEX_WAIT)
    return {"resource": record, "version": _resource_version(record)}


def unregister_resource(inv: Invocation) -> dict[str, Any]:
    with _registry_errors():
        record = _service().unregister(inv.argument("resource_id"), actor=inv.caller,
                                       preserve_files=inv.arguments.get("preserve_files", False),
                                       expected_version=inv.expected_version_for(inv.argument("resource_id")),
                                       **INDEX_WAIT)
    return {**record, "resource_id": inv.argument("resource_id")}


def create_knowledge_file(inv: Invocation) -> dict[str, Any]:
    with _registry_errors():
        return _service().create_knowledge_file(inv.argument("resource_id"), inv.argument("filename"),
            inv.argument("text"), inv.argument("expected_version"), actor=inv.caller)


def update_knowledge_file_name(inv: Invocation) -> dict[str, Any]:
    with _registry_errors():
        return _service().update_knowledge_file_name(inv.argument("resource_id"), inv.argument("filename"),
            inv.argument("expected_version"), actor=inv.caller, operation_id=inv.argument("operation_id") or "")


def move_knowledge_items(inv: Invocation) -> dict[str, Any]:
    with _registry_errors():
        return _service().move_knowledge_items(inv.argument("project_id"), inv.argument("items"),
            actor=inv.caller, operation_id=inv.argument("operation_id") or "")


def check_device_ssh(inv: Invocation) -> dict[str, Any]:
    return _service().check_device_ssh(inv.argument("resource_id"), actor=inv.caller,
                                     timeout_seconds=inv.argument("timeout_seconds") or 15)


def update_device_ssh_credential(inv: Invocation) -> dict[str, Any]:
    return _service().update_device_ssh_credential(inv.argument("resource_id"), inv.argument("password"), actor=inv.caller)


def delete_device_ssh_credential(inv: Invocation) -> dict[str, Any]:
    return _service().delete_device_ssh_credential(inv.argument("resource_id"), actor=inv.caller)


def authorize_ssh_host(inv: Invocation) -> dict[str, Any]:
    from .providers.device import authorize_ssh_host as authorize
    return authorize(inv.argument("host"), inv.argument("hostname") or "", actor=inv.caller)


def run_device_command(inv: Invocation) -> dict[str, Any]:
    return _service().run_device_command(inv.argument("resource_id"), inv.argument("command"), actor=inv.caller)


def update_workbench_page(inv: Invocation) -> dict[str, Any]:
    return _service().update_workbench_page(inv.argument("resource_id"), inv.argument("job_id"),
        inv.argument("base_revision"), inv.argument("html"), actor=inv.caller,
        title=inv.argument("title"), description=inv.argument("description"))


def update_workbench_reverse_plan(inv: Invocation) -> dict[str, Any]:
    return _service().update_workbench_reverse_plan(inv.argument("resource_id"), inv.argument("job_id"),
        inv.argument("plan"), actor=inv.caller)


# -- uploads -----------------------------------------------------------------------


def upload_root() -> Path:
    """One upload store for every deployment.

    Dev and Release share their Conversations, and the router may send one
    user's requests to either (a restart sends them to the other), so an
    upload written through one must be readable through the other.  10-12 an
    image uploaded through Release while Dev restarted was 404 on Dev.
    """

    from management_common.portal.paths import path as portal_path

    return portal_path("uploads")


def _upload_dir(upload_id: str) -> Path:
    if not upload_id.startswith("upload_") or not upload_id[7:].isalnum():
        raise not_found(f"上传不存在：{upload_id}")
    return upload_root() / upload_id


def read_upload(upload_id: str) -> dict[str, Any]:
    directory = _upload_dir(upload_id)
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    if get_directory_cleanup_store().pending_at(directory):
        raise not_found(f"上传已注销：{upload_id}")
    try:
        with secure_paths.open_directory(directory) as descriptor:
            with os.fdopen(secure_paths.open_child(descriptor, "meta.json", os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                    raise invalid("上传元数据无效")
                meta = json.loads(stream.read(65537))
            parts = payload_parts(meta)
            with payload_parent(descriptor, meta) as (parent, name):
                try:
                    info = secure_paths.stat_child(parent, name)
                except FileNotFoundError:
                    pass
                else:
                    if not stat.S_ISREG(info.st_mode):
                        raise invalid("上传文件必须是普通文件")
    except FileNotFoundError:
        raise not_found(f"上传不存在：{upload_id}") from None
    except (ValueError, OSError) as error:
        raise invalid(str(error)) from error
    # The upload belongs to this instance. Legacy absolute paths may point at
    # a retired installation even when its complete upload store was copied.
    path = directory.joinpath(*parts)
    return {**meta, "path": str(path)}


# -- downloads of content larger than one ReadResource result ---------------------------

DOWNLOAD_TTL_SECONDS = 15 * 60
DOWNLOAD_CHUNK_BYTES = 4 * 1024 * 1024

def _content_size(address: str, caller: str, resolved: dict[str, Any]) -> int:
    size = resolved.get("content_size")
    if type(size) is int and size >= 0:
        return size
    path = Path(str(resolved.get("resolved_path") or ""))
    if str(path) not in {"", "."} and path.is_file():
        return path.stat().st_size
    raise invalid(f"{address} 的内容超过 max_bytes，且不支持分段读取")


def iter_content(address: str, caller: str, size: int, start: int = 0, end: int | None = None) -> Iterator[bytes]:
    """Read ``[start, end]`` in chunks; every chunk passes the resource's permission check again."""

    last = size - 1 if end is None else min(end, size - 1)
    position = start
    while position <= last:
        chunk_end = min(position + DOWNLOAD_CHUNK_BYTES - 1, last)
        data, _content_type, _resolved = _service().read_content_range(address, start=position, end=chunk_end, actor=caller)
        if not data:
            return
        yield bytes(data)
        position += len(data)


def _oversized_read(address: str, caller: str) -> dict[str, Any]:
    """Content above ``max_bytes``: its size, digest and a download address for this caller only."""

    resolved = _service().resolve(address, actor=caller)
    size = _content_size(address, caller, resolved)
    digest = hashlib.sha256()
    for chunk in iter_content(address, caller, size):
        digest.update(chunk)
    token = secrets.token_urlsafe(24)
    expires = _now() + timedelta(seconds=DOWNLOAD_TTL_SECONDS)
    content_type = str(resolved.get("media_type") or resolved.get("content_type") or "application/octet-stream")
    record = {"address": address, "caller": caller, "size": size, "version": digest.hexdigest(),
              "content_type": content_type, "expires_at": _iso(expires)}
    from .download_grants import write
    write(upload_root(), token, record)
    return {"content_type": content_type, "version": record["version"], "size": size,
            "download_url": f"/api/resources/download/{token}", "expires_at": record["expires_at"]}


def read_download(token: str, caller: str) -> dict[str, Any]:
    """The download a token grants; only its caller may use it, and only until it expires."""

    from .download_grants import read
    return read(upload_root(), token, caller, _now())


def _write_meta(meta: dict[str, Any]) -> None:
    directory = _upload_dir(meta["upload_id"])
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f".meta.{secrets.token_hex(4)}"
    # Keep identity and filename portable; read_upload supplies the local path.
    stored = {key: value for key, value in meta.items() if key != "path"}
    temporary.write_text(json.dumps(stored, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, directory / "meta.json")


def _new_upload_file(value: str) -> dict:
    try:
        return new_payload_metadata(value)
    except ValueError as error:
        raise invalid(str(error)) from error


def _prepare_upload_payload(directory: Path, meta: dict) -> None:
    with secure_paths.open_directory(directory, payload_parts(meta)[:-1], create=True):
        pass


def _write_upload_payload(directory: Path, meta: dict, data: bytes) -> None:
    """Write exact-name bytes; readiness publishes them after the write completes."""
    with secure_paths.open_directory(directory) as descriptor:
        with payload_parent(descriptor, meta) as (parent, name):
            try:
                fd = secure_paths.open_child(parent, name, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                # Recover a completed byte write whose metadata publication was
                # interrupted. A different file is never silently overwritten.
                with os.fdopen(secure_paths.open_child(parent, name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or stream.read(len(data) + 1) != data:
                        raise InstructionError("instruction.conflict", "上传文件已存在且内容不同")
                return
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            except BaseException:
                secure_paths.unlink_child(parent, name)
                raise


def _purpose_policy(purpose: str) -> dict[str, Any]:
    from management_common import feature_contributions
    from management_portal.identity.avatar_store import MAX_IMAGE_BYTES

    policies = {
        "conversation_attachment": {"max_bytes": MAX_UPLOAD_BYTES},
        "avatar": {"max_bytes": MAX_IMAGE_BYTES,
                   "image_formats": ("image/png", "image/jpeg", "image/webp"),
                   "format_error": "头像格式必须是 PNG、JPEG 或 WebP"},
    }
    for _feature, declared in feature_contributions.contributions("upload.purposes"):
        for name, policy in declared.items():
            if name in policies:
                raise ValueError(f"multiple upload purpose owners: {name}")
            maximum = policy.get("max_bytes")
            if type(maximum) is not int or not 0 < maximum <= MAX_UPLOAD_BYTES:
                raise ValueError(f"invalid upload purpose limit: {name}")
            validator = policy.get("validate")
            if validator is not None and not callable(validator):
                raise ValueError(f"invalid upload purpose validator: {name}")
            policies[name] = policy
    if purpose not in policies:
        raise invalid(f"未登记的上传用途：{purpose}")
    return policies[purpose]


def _purpose_limit(purpose: str) -> int:
    return _purpose_policy(purpose)["max_bytes"]


def _checked_media_type(purpose: str, data: bytes, media_type: str) -> str:
    """Size and type rules of an upload's purpose (decision_61e50306cc79), applied to its bytes."""

    policy = _purpose_policy(purpose)
    if len(data) > policy["max_bytes"]:
        raise invalid(f"文件不能超过 {policy['max_bytes']} 字节")
    if not data and media_type.strip().lower().startswith("image/"):
        raise invalid("图片内容为空（0 字节），请重新复制图片或选择原始图片文件。")
    if policy.get("image_formats"):
        actual_type = _post_image_type(data)
        if actual_type not in policy["image_formats"]:
            raise invalid(policy.get("format_error") or "上传图片格式不符合用途要求")
        return actual_type
    if policy.get("validate") is not None:
        try:
            return policy["validate"](data, media_type)
        except ValueError as exc:
            raise invalid(str(exc)) from exc
    return media_type or "application/octet-stream"


def _check_target(target: str, caller: str) -> None:
    """Where an upload is sent must exist and be open to the caller.

    A conversation attachment names the receiving Resident; any other target
    is a workspace or resource address the caller can write. This creation
    check does not restrict subsequent reads: uploads are readable by every
    active authenticated User or Resident through the upload file owner.
    """

    if target.startswith("resident_"):

        try:
            society().get_resident(target, caller)
        except Exception as exc:  # noqa: BLE001 - invisible and missing Residents look the same
            raise InstructionError("instruction.not_found", f"上传目标不存在：{target}") from exc
        return
    try:
        resolved = _service().resolve(target, actor=caller)
    except Exception as exc:  # noqa: BLE001 - unreadable and missing targets look the same
        raise InstructionError("instruction.not_found", f"上传目标不存在：{target}") from exc
    record = resolved.get("record") if isinstance(resolved.get("record"), dict) else {}
    resource_id = str(record.get("resource_id") or resolved.get("root_id") or "")
    if not resource_id or not resolved.get("exists", True):
        raise InstructionError("instruction.not_found", f"上传目标不存在：{target}")


def _upload_metadata(inv: Invocation) -> dict[str, Any]:
    upload_id = f"upload_{secrets.token_hex(12)}"
    purpose = inv.argument("purpose")
    _purpose_policy(purpose)
    target = inv.argument("target") or ""
    if target:
        _check_target(target, inv.caller)
    return {
        "upload_id": upload_id,
        "purpose": purpose,
        "target": target,
        "created_by": inv.caller,
        "created_at": _iso(_now()),
    }


def create_upload_from_file(inv: Invocation) -> dict[str, Any]:
    from management_common.upload.retention import created

    meta = _upload_metadata(inv)
    upload_id, purpose = meta["upload_id"], meta["purpose"]
    source = inv.argument("source_address")
    data, content_type, resolved = _service().read_content(source, actor=inv.caller, max_bytes=MAX_UPLOAD_BYTES)
    media_type = _checked_media_type(purpose, bytes(data), str(content_type or ""))
    meta.update(_new_upload_file(str(resolved.get("filename") or source.rsplit("/", 1)[-1])))
    directory = _upload_dir(upload_id)
    created(directory, upload_id=upload_id, created_at=meta['created_at'])
    _prepare_upload_payload(directory, meta)
    _write_upload_payload(directory, meta, data)
    meta.update({"media_type": media_type, "size": len(data), "ready": True, "source_address": source})
    _write_meta(meta)
    return {"upload_id": upload_id, "ready": True}


def create_upload(inv: Invocation) -> dict[str, Any]:
    from management_common.upload.retention import created

    meta = _upload_metadata(inv)
    upload_id, purpose = meta["upload_id"], meta["purpose"]
    size = int(inv.argument("size") or 0)
    if size > _purpose_limit(purpose):
        raise invalid(f"文件不能超过 {_purpose_limit(purpose)} 字节")
    meta.update(_new_upload_file(inv.argument("file_name") or "file"))
    expires = _now() + timedelta(seconds=UPLOAD_TTL_SECONDS)
    meta.update({
        "media_type": inv.argument("media_type"), "size": size,
        "ready": False, "expires_at": _iso(expires),
    })
    created(_upload_dir(upload_id), upload_id=upload_id, created_at=meta['created_at'])
    _prepare_upload_payload(_upload_dir(upload_id), meta)
    _write_meta(meta)
    return {"upload_id": upload_id, "ready": False, "upload_url": f"/api/uploads/{upload_id}", "expires_at": meta["expires_at"]}


def publish_generated_file(*, owner_id: str, actor: str, file_name: str, media_type: str, data: bytes) -> dict:
    """Publish service-produced bytes in the existing authenticated upload boundary.

    This internal writer takes bytes, never a caller-supplied path or provenance claim.
    Its deterministic identity makes publication after a worker recovery idempotent.
    """
    import hashlib
    from management_common.configuration_files import atomic_json
    from management_common.upload.retention import created, consumed
    if not actor or not owner_id or not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("Invalid generated file")
    file_fields = _new_upload_file(file_name)
    name = file_fields["file_name"]
    digest = hashlib.sha256(data).hexdigest()
    upload_id = "upload_" + hashlib.sha256(f"{owner_id}/{name}/{digest}".encode()).hexdigest()[:24]
    directory = _upload_dir(upload_id)
    if not (directory / "meta.json").exists():
        stamp = _iso(_now())
        created(directory, upload_id=upload_id, created_at=stamp)
        _prepare_upload_payload(directory, file_fields)
        _write_upload_payload(directory, file_fields, data)
        atomic_json(directory / "meta.json", {
            "upload_id": upload_id, "purpose": "conversation_attachment", "target": "",
            "created_by": actor, "created_at": stamp, **file_fields,
            "media_type": media_type, "size": len(data), "ready": True,
        })
    consumed(directory, owner_id=owner_id)
    return {"file_reference": {"upload_id": upload_id}, "address": f"/api/uploads/{upload_id}",
            "sha256": digest, "size": len(data), "media_type": media_type}


def _post_image_type(data: bytes) -> str:
    """A notice board image must be a readable PNG, JPEG, GIF or WebP picture."""

    import io

    from PIL import Image

    if len(data) > POST_IMAGE_MAX_BYTES:
        raise invalid(f"图片不能超过 {POST_IMAGE_MAX_BYTES // (1024 * 1024)} MB")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image_format = str(image.format or "").upper()
            width, height = image.size
            image.verify()
    except Exception as exc:  # noqa: BLE001 - any decoder failure means "not an image"
        raise invalid("上传的文件不是可读取的图片") from exc
    if width <= 0 or height <= 0 or width * height > POST_IMAGE_MAX_PIXELS:
        raise invalid("图片尺寸超出限制")
    media_type = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}.get(image_format)
    if media_type is None:
        raise invalid("图片格式必须是 PNG、JPEG、GIF 或 WebP")
    return media_type


def complete_upload(upload_id: str, data: bytes, *, actor: str) -> dict[str, Any]:
    """Write the bytes of a pending upload (the data channel behind ``upload_url``)."""

    # The data channel runs on independent request threads/processes. Open the
    # stable lock without following links, then serialize readiness and writes.
    # Release directory pins before path-based atomic metadata replacement:
    # Windows pins intentionally disallow rename/delete operations below them.
    try:
        with secure_paths.open_directory(_upload_dir(upload_id)) as directory:
            fd = secure_paths.open_child(directory, '.write.lock', os.O_CREAT | os.O_RDWR)
        with os.fdopen(fd, 'a+b') as stream, lock_stream(stream):
            return _complete_upload_locked(upload_id, data, actor=actor)
    except FileNotFoundError as error:
        raise not_found(f'上传不存在：{upload_id}') from error


def _complete_upload_locked(upload_id: str, data: bytes, *, actor: str) -> dict[str, Any]:

    meta = read_upload(upload_id)
    # Authentication supplies stable principal IDs; recheck ownership under the
    # write lock, including recovery after bytes were written but not published.
    if not isinstance(actor, str) or not actor or actor != meta.get("created_by"):
        raise InstructionError("instruction.forbidden", "只有创建上传的人能写入字节")
    if meta.get("ready"):
        raise InstructionError("instruction.conflict", "这个上传已经完成")
    if meta.get("expires_at") and meta["expires_at"] < _iso(_now()):
        raise InstructionError("instruction.conflict", "上传的数据通道已经过期")
    if len(data) != int(meta.get("size") or 0):
        raise invalid(f"字节数与声明的 size 不一致：{len(data)} ≠ {meta.get('size')}")
    meta["media_type"] = _checked_media_type(str(meta.get("purpose") or ""), data, str(meta.get("media_type") or ""))
    _write_upload_payload(_upload_dir(upload_id), meta, data)
    meta["ready"] = True
    meta.pop("expires_at", None)
    _write_meta(meta)
    return {"upload_id": upload_id, "ready": True, "size": len(data)}


# -- workspace files ---------------------------------------------------------------


@contextmanager
def _workspace_directory(root: Path, parts: tuple[str, ...]) -> Iterator[int]:
    """Open the parent directory of a workspace file without following symlinks."""

    with secure_paths.open_directory(root, parts[:-1], create=True) as directory:
        yield directory


def _expected_file_version(inv: Invocation, address: str) -> str:
    """The content digest the caller read, when it asked for a version check."""

    expected = inv.expected_version
    if isinstance(expected, dict):
        expected = expected.get(address)
    return str(expected) if expected not in (None, "") else ""


def update_workspace_file(inv: Invocation) -> dict[str, Any]:
    from .providers.workspace import _root

    address = inv.argument("address")
    if address.startswith("/"):
        raise invalid("UpdateWorkspaceFile 只接受 <workspace-id>/file/<相对路径>，不接受绝对路径")
    from .providers.folder_files import file_parts, hidden

    try:
        parsed = _service().parse_address(address)
        parts = file_parts("/".join(parsed.suffix))
        if not parts:
            raise ValueError("A file path is required")
    except ValueError as exc:
        raise invalid("地址应为 <workspace-id>/file/<相对路径>") from exc
    root_id = parsed.root_id
    relative = "/".join(parts)

    if hidden(parts):
        raise InstructionError("instruction.forbidden", "不能写入隐藏或敏感路径（以 . 开头，或 secrets、credentials 等目录）")
    content = str(inv.argument("content") or "")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_WORKSPACE_TEXT_BYTES:
        raise invalid(f"文件内容不能超过 {MAX_WORKSPACE_TEXT_BYTES} 字节")
    record = _service().get(root_id, actor=inv.caller)

    root = _root(record)
    if not society().workspace_reaches(inv.caller, root_id, write=True, path=str(root / relative)):
        raise InstructionError("instruction.forbidden", f"无权写入 {root_id}")
    expected = _expected_file_version(inv, address)
    with _workspace_directory(root, parts) as directory, secure_paths.lock_directory(directory):
        name = parts[-1]
        # Compare and replace under one lock on the parent directory.
        current = ""
        try:
            existing = secure_paths.stat_child(directory, name)
            if not stat.S_ISREG(existing.st_mode):
                raise invalid("目标不是普通文件")
            if expected:
                handle = secure_paths.open_child(directory, name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
                with os.fdopen(handle, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise invalid("目标不是普通文件")
                    current = hashlib.sha256(stream.read()).hexdigest()
        except FileNotFoundError:
            pass
        if expected and current != expected:
            raise InstructionError(
                "instruction.version_conflict", "文件内容已经变化，未写入",
                details={"address": address, "current_version": current},
            )
        # The target may already fill the filesystem's component-length limit.
        temporary = f".portal-write-{secrets.token_hex(16)}.tmp"
        fd = secure_paths.open_child(directory, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o664)
        try:
            with os.fdopen(fd, "wb") as stream:
                secure_paths.prepare_child_permissions(directory, temporary, name, 0o664)
                stream.write(encoded)
            secure_paths.replace_child(directory, temporary, name)
        except BaseException:
            try:
                secure_paths.unlink_child(directory, temporary)
            except FileNotFoundError:
                pass
            raise
        written = secure_paths.stat_child(directory, name)
    _service().notify_source_changed(resource_id=root_id, resource_type="workspace", kind="updated")
    return {
        "version": hashlib.sha256(encoded).hexdigest(),
        "modified_at": _iso(datetime.fromtimestamp(written.st_mtime, timezone.utc)),
    }


# -- projects ----------------------------------------------------------------------


# The team section of a Project shows these; its resource counts and recent
# changes list the rest (decision_46c37026e8ea).
TEAM_RESOURCE_TYPES = frozenset({"lineage", "resident", "workspace", "family"})
RECENT_PROJECT_CHANGES = 20
# Team summaries come from SocietyService and resource reads from the index;
# a Project read runs them side by side.
_TEAM_READS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="project-team-read")


def _read_teams(project_ids: list[str], actor: str) -> Future:

    teams = society().project_teams
    return _TEAM_READS.submit(contextvars.copy_context().run, teams, project_ids, actor)


def _resources(actor: str, **query: Any) -> Iterator[dict[str, Any]]:
    """Every resource the actor may see that matches ``query``, read page by page."""
    offset = 0
    while True:
        page = _service().query(actor=actor, limit=5000, offset=offset, include_attributes=True, **query)
        resources = [item for item in page.get("resources") or [] if isinstance(item, dict)]
        yield from resources
        offset += len(resources)
        if not resources or offset >= int(page.get("total") or 0):
            return


def _project_record(project_id: str, actor: str) -> dict[str, Any]:
    # Project identity belongs to the live registry, not the asynchronously
    # refreshed discovery index. This also authorizes the current root.
    try:
        record = _service().get(project_id, actor=actor)
    except KeyError:
        raise not_found(f"Project 不存在：{project_id}") from None
    if record.get('resource_type') != 'project':
        raise not_found(f"Project 不存在：{project_id}")
    return record


def _modified_at(item: dict[str, Any]) -> str:
    return str((item.get("source") or {}).get("modified_at") or "")


def _project_fields(record: dict[str, Any]) -> dict[str, Any]:
    from management_portal.identity.avatar_store import get_scope_avatar

    attributes = record.get("attributes") or {}
    project_id = str(record.get("resource_id") or "")
    return {
        "project_id": project_id,
        "status": str(attributes.get("status") or ""),
        "project_type": str(attributes.get("project_type") or ""),
        "description": str(record.get("summary") or ""),
        "ddl": str(attributes.get("ddl") or ""),
        "tags": [str(tag) for tag in attributes.get("tags") or []],
        # Without its own avatar a Project shows its initial.
        "avatar": get_scope_avatar("project", project_id) if project_id else None,
    }


def list_projects(inv: Invocation) -> dict[str, Any]:
    state = _service().projection_state("project")
    if not isinstance(state, dict):
        raise RuntimeError("Project projection must be an object")
    for key in ("project_ids", "status_vocab"):
        if key in state and not isinstance(state[key], list):
            raise RuntimeError(f"Project projection {key} must be an array")
    order = {str(project_id): index for index, project_id in enumerate(state.get("project_ids", []))}
    records = sorted(_resources(inv.caller, resource_types=["project"]), key=lambda item: (
        order.get(str(item.get("resource_id") or ""), len(order)), str(item.get("resource_id") or "").casefold()))
    ids = [str(record.get("resource_id") or "") for record in records]
    reading = _read_teams(ids, inv.caller) if ids else None
    changed = _service().project_changes(ids, actor=inv.caller) if ids else {}
    teams = reading.result() if reading else {}
    projects = []
    for record in records:
        fields = _project_fields(record)
        team = teams.get(fields["project_id"]) or {}
        projects.append({
            **fields,
            "project_resident_id": str(team.get("project_resident_id") or ""),
            "lineage_count": len(team.get("lineages") or []),
            "resident_count": int(team.get("resident_count") or 0),
            "running_resident_count": int(team.get("running_resident_count") or 0),
            "last_changed_at": changed.get(fields["project_id"], ""),
        })
    return {"projects": projects, "status_vocab": _status_vocab(state)}


def _status_vocab(state: dict[str, Any]) -> list[str]:
    return [str(item) for item in state.get("status_vocab") or []]


def create_project(inv: Invocation) -> dict[str, Any]:
    fields = {
        "id": inv.argument("project_id"),
        "project_type": inv.argument("project_type"),
    }
    for name in ("description", "status", "ddl", "tags", "language"):
        if inv.argument(name) is not None:
            fields[name] = inv.argument(name)
    record = _register_resource("project", fields, inv.caller,
                                operation_id=('CreateProject:' + inv.idempotency_key) if getattr(inv, 'idempotency_key', '') else getattr(inv, 'instruction_id', ''))
    return {"project": record}


def get_project(inv: Invocation) -> dict[str, Any]:
    from .providers.project import project_summary

    project_id = inv.argument("project_id")
    record = _project_record(project_id, inv.caller)
    resource_id = str(record.get("resource_id") or project_id)
    reading = _read_teams([resource_id], inv.caller)
    try:
        summary = project_summary(resource_id)
    except (FileNotFoundError, KeyError):
        summary = {"exists": False, "text": ""}
    counts: dict[str, int] = {}
    changes: list[dict[str, Any]] = []
    # Counting checks every resource of the Project; a caller that needs only the registry and team skips it.
    for item in _resources(inv.caller, projects=[resource_id]) if inv.argument("include_resources") is not False else ():
        resource_type = str(item.get("resource_type") or "")
        if resource_type == "project" or resource_type in TEAM_RESOURCE_TYPES:
            continue
        counts[resource_type] = counts.get(resource_type, 0) + 1
        changes.append({"resource_id": str(item.get("resource_id") or ""), "resource_type": resource_type,
                        "title": str(item.get("title") or ""), "url": str(item.get("url") or ""),
                        "modified_at": _modified_at(item)})
    changes.sort(key=lambda item: item["modified_at"], reverse=True)
    team = reading.result()[resource_id]
    fields = _project_fields(record)
    del fields["project_id"]
    return {"project": {**record, **fields}, "summary": summary, "team": team,
            "resource_counts": dict(sorted(counts.items())), "recent_changes": changes[:RECENT_PROJECT_CHANGES],
            "status_vocab": _status_vocab(_service().projection_state("project"))}


def update_project(inv: Invocation) -> dict[str, Any]:
    from .providers.project import save_project_summary

    project_id = inv.argument("project_id")
    record = _project_record(project_id, inv.caller)
    resource_id = str(record.get("resource_id") or project_id)
    changes = dict(inv.argument("changes") or {})
    unknown = sorted(set(changes) - {"status", "ddl", "project_type", "description", "tags", "summary", "avatar"})
    if unknown:
        raise invalid("changes 只能包含 status、ddl、project_type、description、tags、summary 与 avatar")
    summary = changes.pop("summary", None)
    has_avatar = "avatar" in changes
    avatar = changes.pop("avatar", None)
    # The Project provider changes one registry field per update (decision_4648f7fa3295).
    for field, value in changes.items():
        record = _service().update(
            resource_id, {"field": field, "value": value}, actor=inv.caller, resource_type="project",
        )
    if summary is not None:
        save_project_summary(resource_id, str(summary))
    if has_avatar:
        from management_portal.resources.avatar_uploads import change_avatar; from management_portal.identity.avatar_store import scope_avatar_store, scope_subject

        try:
            record = {**record, "avatar": change_avatar(scope_avatar_store(), scope_subject("project", resource_id), avatar, inv.caller)}
        except ValueError as exc:
            raise invalid(str(exc)) from exc
    return {"project": record}


def delete_project(inv: Invocation) -> dict[str, Any]:
    from .project_deletion_effects import finish

    project_id = inv.argument("project_id")
    try:
        contents = society().delete_project(project_id, inv.caller)
    except KeyError as exc:
        raise not_found(f"Project 不存在：{project_id}") from exc
    return finish(contents)


def get_project_deletion(inv: Invocation) -> dict[str, Any]:
    from .project_deletion_effects import status_for_actor

    try:
        return status_for_actor(inv.argument('project_id'), inv.caller)
    except KeyError as exc:
        raise not_found('Project deletion is not available to this caller') from exc


def rename_project(inv: Invocation) -> dict[str, Any]:

    record = _project_record(inv.argument("project_id"), inv.caller)
    try:
        result = society().rename_project(
            str(record.get("resource_id") or inv.argument("project_id")), inv.argument("new_project_id"),
            inv.caller, dry_run=bool(inv.argument("dry_run")), entry=inv.context.entry,
        )
        if not inv.argument("dry_run"):
            projection = _service().notify_source_changed(
                path=str(result.get("path") or ""), resource_type="project",
                kind="moved", wait=True,
            )
            if not projection.get("finished"):
                raise InstructionError("instruction.projection_pending",
                    "Project renamed; resource discovery refresh is pending",
                    commit_state="committed", details={"project_id": result.get("project_id")})
        return result
    except KeyError as exc:
        raise not_found(str(exc.args[0] if exc.args else exc)) from exc


# -- permissions -------------------------------------------------------------------


def _permission_check_arguments(instruction, arguments, *, actor, principal_id):
    if instruction in {"ApplyLineageChanges", "GetLineageChangesPreview"}:

        # The subject is judged by PAR; it never becomes the caller of this
        # owner port. Society validates the request and derives exact targets.
        return society().describe_lineage_change_permissions(
            arguments, actor=actor)
    return arguments


def permission_instruction(inv: Invocation) -> dict[str, Any]:
    """A permission instruction, answered by the permission system that is on (decision_22227d0ad075).

    Creating a scheme, changing its rules and activating it generate or bring
    up to date a scheme's instance from the objects this service knows.
    """
    from management_portal import permission_system
    from management_portal.hatg.declarations import target_value

    # The envelope's expected_version for the object the call targets (a scheme or an entry), compared by its handler.
    expected = inv.expected_version_for(target_value(inv.declaration, inv.call.arguments))
    if inv.name in {"GetPermissionSchemeCreatePreview", "GetPermissionSchemeUpdatePreview",
                    "GetPermissionSchemeActivationPreview"}:
        from management_portal.permission_system.facts import collect_portal_facts
        from .runtime import readonly_index_snapshot

        collect_facts = lambda: collect_portal_facts(
            read_only=True,
            index_snapshot=readonly_index_snapshot,
            resident_workspaces=society().readonly_resident_workspaces,
        )
    else:
        collect_facts = lambda: _service().permission_facts()
    options = {"derive_arguments": _permission_check_arguments} if inv.name == "CheckInstructionPermission" else {}
    return permission_system.manage(inv.name, dict(inv.arguments), actor=inv.caller,
                                    collect_facts=collect_facts, expected_version=expected,
                                    **options)


PERMISSION_INSTRUCTIONS = (
    "GetPermissionSystem", "ListPermissionSchemes", "GetPermissionScheme", "CreatePermissionScheme",
    "UpdatePermissionScheme", "DeletePermissionScheme", "ActivatePermissionScheme", "GetPermissionNode",
    "GetPermissionSchemeCreatePreview", "GetPermissionSchemeUpdatePreview", "GetPermissionSchemeActivationPreview",
    "SearchPermissionNodes", "ListPermissionEntries", "CreatePermissionEntry", "UpdatePermissionEntry",
    "DeletePermissionEntry", "GetEffectivePermissions", "CheckPermission", "CheckInstructionPermission",
    "CreateTemporaryCredential", "UpdateTemporaryCredential", "RevokeTemporaryCredential",
)


from .directory import isa as directory_isa


def correct_resource_lifecycle_association(inv):
    from .lifecycle_associations import correct
    return correct(inv, _service())


def query_resource_catalog(inv):
    args = page_arguments(inv.arguments)
    page = _service().query(actor=inv.caller, **args)
    count = len(page["resources"])
    following = max(0, args.get("offset", 0)) + count
    if count and following < page["total"]:
        return {**page, "next_cursor": offset_cursor(following)}
    return page


def catalog_record(inv):
    resource_id = inv.argument("resource_id").strip()
    if not resource_id or "/" in resource_id:
        raise invalid("resource_id required")
    return _service().get(resource_id, actor=inv.caller)


def refresh_resource_index(inv):
    adapters = inv.argument("adapters", [])
    if not isinstance(adapters, list) or any(not isinstance(name, str) or not name.strip() for name in adapters):
        raise invalid("adapters 必须是适配器名称列表")
    return _service().refresh(adapters=adapters, path="", wait=inv.argument("wait", False),
                              timeout=inv.argument("timeout", 180))


HANDLERS = {
    "QueryResourceCatalog": query_resource_catalog,
    "SuggestCatalogResources": lambda inv: _service().suggest(actor=inv.caller, q=inv.argument("q", ""),
        resource_type=inv.argument("resource_type", ""), limit=min(inv.argument("limit", 30), 100)),
    "GetCatalogRecord": catalog_record,
    "GetResourceIndexStatus": lambda inv: _service().status(),
    "RefreshResourceIndex": refresh_resource_index,
    'CorrectResourceLifecycleAssociation': correct_resource_lifecycle_association,
    "CreateWorkspace": lambda inv: directory_isa.create_workspace(inv, _service()),
    "RegisterWorkspace": lambda inv: directory_isa.create_workspace(inv, _service()),
    "GetDirectoryCleanup": lambda inv: directory_isa.cleanup_status(inv, _service()),
    **dict.fromkeys(PERMISSION_INSTRUCTIONS, permission_instruction),
    "SearchResources": search_resources,
    "ResolveResource": resolve_resource,
    "ReadResource": read_resource,
    "ListResourceFiles": list_resource_files,
    "GetResourceType": get_resource_type,
    "ListResourceTypes": list_resource_types,
    "SetResourceTypeEnabled": set_resource_type_enabled,
    "RegisterResource": register_resource,
    "UpdateResource": update_resource,
    "UnregisterResource": unregister_resource,
    "CreateKnowledgeFile": create_knowledge_file,
    "UpdateKnowledgeFileName": update_knowledge_file_name,
    "MoveKnowledgeItems": move_knowledge_items,
    "CheckDeviceSsh": check_device_ssh,
    "UpdateDeviceSshCredential": update_device_ssh_credential,
    "DeleteDeviceSshCredential": delete_device_ssh_credential,
    "RunDeviceCommand": run_device_command,
    "AuthorizeSshHost": authorize_ssh_host,
    "UpdateWorkbenchPage": update_workbench_page,
    "UpdateWorkbenchReversePlan": update_workbench_reverse_plan,
    "CreateUpload": create_upload,
    "CreateUploadFromFile": create_upload_from_file,
    "UpdateWorkspaceFile": update_workspace_file,
    "CreateProject": create_project,
    "ListProjects": list_projects,
    "GetProject": get_project,
    "UpdateProject": update_project,
    "DeleteProject": delete_project,
    "GetProjectDeletion": get_project_deletion,
    "RenameProject": rename_project,
}


def binding() -> OwnerBinding:
    return OwnerBinding(owner="resource", handlers=HANDLERS, streams={}, version_of=version_of, recover_projections=recover_projections,
                        authorization_arguments=_authorization_arguments)


def _authorization_arguments(declaration, arguments, context):
    if declaration.name in {"ReadResource", "ResolveResource", "ListResourceFiles"}:
        from .upload_files import file_reference

        if file_reference(arguments.get("address")) is not None:
            return arguments
        return {**arguments, "address": _service().parse_address(arguments.get("address")).root_id}
    return arguments


def version_of(inv: Invocation, object_id: str) -> Any:
    """Version token of the target resource; other envelope keys are not looked up."""

    # Only the instruction's own target is compared, so an envelope cannot probe
    # objects the call does not touch. UpdateWorkspaceFile compares under the
    # file's directory lock, UpdateResource passes the token on to the resource's
    # provider, and an upload is immutable once written and has no token.
    versioned = {"UnregisterResource", "CreateKnowledgeFile", "UpdateKnowledgeFileName",
                 "UpdateDeviceSshCredential", "DeleteDeviceSshCredential", "RunDeviceCommand",
                 "UpdateWorkbenchPage", "UpdateWorkbenchReversePlan", "CheckDeviceSsh", "MoveKnowledgeItems"}
    target = "project_id" if inv.name == "MoveKnowledgeItems" else "resource_id"
    if inv.name not in versioned or object_id != inv.argument(target):
        return None
    # The same token GetResource reports.
    return _resource_version(_service().get(object_id, actor=inv.caller))


def build_kernel() -> InstructionKernel:
    from management_portal.permission_system import authorize_instruction
    from management_portal.hatg.store import ExecutionStore

    return InstructionKernel(binding(), authorizer=authorize_instruction, store=ExecutionStore(_execution_database()))


def _execution_database():
    from management_common.portal.database import portal_database

    return portal_database(schema="resource_instructions")
