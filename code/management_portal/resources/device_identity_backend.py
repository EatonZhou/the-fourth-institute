from __future__ import annotations
from management_common.product_environment import mirror_product_env
from management_common.ssh_runtime import ssh_executable
from management_common.file.permissions import atomic_write_private_bytes, read_private_bytes

from management_common.portal.paths import path as portal_path
from management_common.site.config import read_site_config
from management_common.clock import utc_now_iso
from management_common.text_values import stripped_text
from management_common.principal.principal_core import actor_principal, validate_user_id

import copy
import json
import os
import re
import stat
import subprocess
import tempfile
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterable
from management_portal.resources.portal import portal_url_for_address


from management_portal.resources import get_resource_service
from management_portal.resources.registry_store import announce_registry_changes
from . import device_store
from management_portal.runtime.shared_state import atomic_replace_json


REGISTRY_SCHEMA = "tfi.device"
STATUS_SCHEMA = "tfi.device_status"
DEVICE_COLLECTION = "device"
DEFAULT_STATUS_PATH = portal_path("cache") / "devices" / "status.json"
DEFAULT_DEVICE_SECRET_ROOT = portal_path('secrets') / "devices"

_RESOURCE_SERVICE = get_resource_service()
_STATUS_LOCK = threading.RLock()
_KIND_RE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
_SSH_HOST_RE = re.compile(r"^(?!-)[A-Za-z0-9_.:@%+\[\]-]+$")
_RECORD_FIELDS = frozenset(
    {
        "schema",
        "device_id",
        "name",
        "description",
        "device_kind",
        "lifecycle",
        "hostname",
        "location",
        "network",
        "access_methods",
        "use_scope",
        "scope_owner",
        "monitor",
        "parent_device_id",
        "gpu_index",
        "gpu_uuid",
        "model",
        "created_at",
        "updated_at",
    }
)
def _string_list(value: object, *, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"device field {field} must be an array")
    output: list[str] = []
    seen: set[str] = set()
    for raw in value:
        clean = stripped_text(raw)
        key = clean.casefold()
        if clean and key not in seen:
            seen.add(key)
            output.append(clean)
    return output


def _mapping(value: object, *, field: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"device field {field} must be an object")
    return dict(value)


def _device_password_path(
    device_id: str,
    secret_root: str | Path | None = None,
) -> Path:
    clean_id = stripped_text(device_id)
    _RESOURCE_SERVICE.validate_id(clean_id, "device")
    return Path(secret_root or DEFAULT_DEVICE_SECRET_ROOT).expanduser() / f"{clean_id}.ssh-password"


def save_device_ssh_password(
    device_id: str,
    password: str,
    *,
    secret_root: str | Path | None = None,
) -> dict[str, Any]:
    clean_password = str(password or "")
    if not clean_password:
        raise ValueError("SSH password required")
    if len(clean_password) > 1024 or any(char in clean_password for char in "\r\n\0"):
        raise ValueError("SSH password contains unsupported characters")
    path = _device_password_path(device_id, secret_root)
    atomic_write_private_bytes(path, clean_password.encode("utf-8"))
    return {"resource_id": stripped_text(device_id), "credential_saved": True}


def delete_device_ssh_password(
    device_id: str,
    *,
    secret_root: str | Path | None = None,
) -> dict[str, Any]:
    path = _device_password_path(device_id, secret_root)
    existed = path.exists()
    path.unlink(missing_ok=True)
    return {
        "resource_id": stripped_text(device_id),
        "credential_saved": False,
        "deleted": existed,
    }


def has_device_ssh_password(
    device_id: str,
    *,
    secret_root: str | Path | None = None,
) -> bool:
    path = _device_password_path(device_id, secret_root)
    try:
        read_private_bytes(path, required_mode=0o600)
    except (FileNotFoundError, PermissionError):
        return False
    return True


def read_device_ssh_password(
    device_id: str,
    *,
    secret_root: str | Path | None = None,
) -> str:
    path = _device_password_path(device_id, secret_root)
    try:
        return read_private_bytes(path, required_mode=0o600).decode("utf-8")
    except FileNotFoundError:
        return ""


def _scope_fields(scope, owner="", *, check_members=False):
    """Missing scope means legacy sharing. Only the server supplies the owner."""
    if not isinstance(scope, dict) or set(scope) - {"mode", "principals"}:
        raise ValueError("设备使用范围格式无效")
    mode = scope.get("mode")
    members = scope.get("principals", [])
    if mode not in ("all", "personal", "selected") or not isinstance(members, list):
        raise ValueError("设备使用范围无效")
    if (mode == "selected") != bool(members):
        raise ValueError("仅指定对象模式需要填写至少一个用户名或 Resident ID")
    if mode == "all":
        return {"use_scope": {"mode": "all"}, "scope_owner": ""}
    if not owner:
        raise ValueError("设置受限范围需要已认证的用户身份")
    ids = set()
    for member in members:
        if not isinstance(member, str):
            raise ValueError("授权对象应为用户名或 Resident ID")
        principal = actor_principal(member.strip())
        if principal.kind not in ("user", "resident"):
            raise ValueError("授权对象应为用户名或 Resident ID")
        if check_members:
            from management_portal.permission_system import categories, runtime_ports
            if principal.kind == "user":
                exists = categories.accounts().is_configured(principal.id)
            else:
                try:
                    exists = bool(runtime_ports.resource_facts().descriptors().get(principal.id))
                except KeyError:
                    exists = False
            if not exists:
                raise ValueError(f"授权对象不存在：{principal.id}")
        ids.add(principal.id)
    return {"use_scope": {"mode": mode, "principals": sorted(ids)}, "scope_owner": validate_user_id(owner)}


def _scope_user(actor):
    from management_portal import permission_system
    from management_portal.permission_system.personal_ama import owner_of

    if not actor:
        return ""
    principal = actor_principal(actor)
    if principal.kind == "user":
        return principal.id
    if principal.kind == "resident":
        owner = owner_of(actor)
        if owner and permission_system.on_behalf_of(actor) == owner:
            return owner
    return ""


def _scope_permits(actor, record):
    from management_portal import permission_system
    from management_portal.permission_system.personal_ama import owner_of

    scope = record.get("use_scope", {"mode": "all"})
    if scope == {"mode": "all"}:
        return True
    owner = record.get("scope_owner")
    if not actor or not owner or scope.get("mode") not in ("personal", "selected"):
        return False
    selected = scope.get("principals", []) if scope["mode"] == "selected" else []
    principal = actor_principal(actor)
    if principal.kind == "user":
        return actor == owner or actor in selected
    if principal.kind != "resident" or (actor not in selected and owner_of(actor) != owner):
        return False
    # A shared or delegated task must not borrow a personal Resident's identity.
    initiator = permission_system.on_behalf_of(actor)
    return bool(initiator and (initiator == owner or initiator in selected))


def _scope_root(device_id, get):
    record = get(device_id) or {}
    parent = record.get("parent_device_id")
    if parent:
        record = get(parent)
        if not record:
            raise PermissionError("无法确认父设备使用范围")
    return record


def _can_manage_scope(actor, record):
    from management_portal import permission_system

    user = _scope_user(actor)
    return bool(user and record.get("scope_owner") in (None, "", user)
                and permission_system.allows_roles(actor, [("@admin", record["device_id"])]))


def _in_scope(actor, record):
    return _scope_permits(actor, record) and (
        not record.get("scope_owner") or allows_device_ssh(actor, record["device_id"]))


def require_device_scope(actor: str, device_id: str, *, manage=False) -> None:
    """Device use is bounded by the owner's scope in addition to the ISA/terminal checks."""
    record = _scope_root(device_id, device_store.get)
    if record.get("use_scope", {"mode": "all"}) == {"mode": "all"}:
        return
    allowed = _can_manage_scope(actor, record) if manage else _in_scope(actor, record)
    if not allowed:
        raise PermissionError("当前身份或任务发起者不在设备使用范围内")


def _normalize_record(raw: dict[str, Any], document_id: str) -> dict[str, Any]:
    unknown = sorted(set(raw) - _RECORD_FIELDS)
    if unknown:
        raise ValueError(
            f"device registry {document_id} contains unsupported fields: "
            + ", ".join(unknown)
        )
    # Device records are consumed by their fields, not by a format version.
    # The identity, topology and connection-parameter checks remain below.
    device_id = stripped_text(raw.get("device_id"))
    _RESOURCE_SERVICE.validate_id(device_id, "device")
    if document_id != device_id:
        raise ValueError(f"device registry document does not match device_id: {document_id}")

    name = stripped_text(raw.get("name"))
    device_kind = stripped_text(raw.get("device_kind"))
    if not name:
        raise ValueError(f"device registry {document_id} has no name")
    if not _KIND_RE.fullmatch(device_kind):
        raise ValueError(f"device registry {document_id} has an invalid device_kind")

    network = _mapping(raw.get("network"), field="network")
    unknown_network = sorted(set(network) - {"primary_ip", "mac_addresses"})
    if unknown_network:
        raise ValueError(
            f"device registry {document_id} contains unsupported network fields: "
            + ", ".join(unknown_network)
        )
    network = {
        "primary_ip": stripped_text(network.get("primary_ip")),
        "mac_addresses": _string_list(
            network.get("mac_addresses"),
            field="network.mac_addresses",
        ),
    }

    access_methods = _mapping(raw.get("access_methods"), field="access_methods")
    unknown_access_methods = sorted(set(access_methods) - {"ssh"})
    if unknown_access_methods:
        raise ValueError(
            f"device registry {document_id} contains unsupported access methods: "
            + ", ".join(unknown_access_methods)
        )
    ssh = _mapping(access_methods.get("ssh"), field="access_methods.ssh")
    unknown_ssh = sorted(
        set(ssh) - {"host", "config_path", "user", "port", "identity_file"}
    )
    if unknown_ssh:
        raise ValueError(
            f"device registry {document_id} contains unsupported SSH fields: "
            + ", ".join(unknown_ssh)
        )
    ssh_port: int | None = None
    if ssh.get("port") not in (None, ""):
        try:
            ssh_port = int(ssh.get("port"))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"device registry {document_id} has an invalid SSH port"
            ) from exc
        if not 1 <= ssh_port <= 65535:
            raise ValueError(f"device registry {document_id} has an invalid SSH port")
    ssh_host = stripped_text(ssh.get("host"))
    if ssh_host and not _SSH_HOST_RE.fullmatch(ssh_host):
        raise ValueError(f"device registry {document_id} has an invalid SSH host")
    normalized_ssh = {
        "host": ssh_host,
        "config_path": stripped_text(ssh.get("config_path")),
        "user": stripped_text(ssh.get("user")),
        "port": ssh_port,
        "identity_file": stripped_text(ssh.get("identity_file")),
    }
    for field in ('config_path', 'identity_file'):
        value = normalized_ssh[field]
        if value and (not Path(value).is_absolute() or '..' in Path(value).parts
                      or any(ord(c) < 32 for c in value)):
            raise ValueError('Device SSH paths must be absolute host file paths')
    if any(value not in ("", None) for value in normalized_ssh.values()) and not ssh_host:
        raise ValueError(
            f"device registry {document_id} configures SSH without a host"
        )
    access_methods = {"ssh": normalized_ssh} if ssh_host else {}

    monitor = _mapping(raw.get("monitor"), field="monitor")
    unknown_monitor = sorted(set(monitor) - {"kind", "expected_gpu_count", "transport"})
    if unknown_monitor:
        raise ValueError(
            f"device registry {document_id} contains unsupported monitor fields: "
            + ", ".join(unknown_monitor)
        )
    try:
        expected_gpu_count = int(monitor.get("expected_gpu_count") or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"device registry {document_id} has an invalid expected_gpu_count"
        ) from exc
    monitor = {
        "kind": stripped_text(monitor.get("kind")),
        "expected_gpu_count": expected_gpu_count,
        "transport": stripped_text(monitor.get("transport")) or "ssh",
    }
    if monitor["transport"] not in {"local", "ssh"}:
        raise ValueError("GPU monitor transport must be local or ssh")

    parent_device_id = stripped_text(raw.get("parent_device_id"))
    if parent_device_id:
        _RESOURCE_SERVICE.validate_id(parent_device_id, "device")

    gpu_index: int | None = None
    if raw.get("gpu_index") is not None:
        try:
            gpu_index = int(raw.get("gpu_index"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"device registry {document_id} has an invalid gpu_index") from exc
        if gpu_index < 0:
            raise ValueError(f"device registry {document_id} has a negative gpu_index")

    if device_kind == "gpu_server":
        if parent_device_id or gpu_index is not None or stripped_text(raw.get("gpu_uuid")):
            raise ValueError(f"GPU server {device_id} cannot be a child GPU")
        if monitor["kind"] != "nvidia_smi" or expected_gpu_count < 1:
            raise ValueError(f"GPU server {device_id} has no valid monitor configuration")
        if monitor["transport"] == "ssh" and not access_methods.get("ssh", {}).get("host"):
            raise ValueError(f"GPU server {device_id} has no SSH host")
    elif device_kind == "gpu":
        if not parent_device_id:
            raise ValueError(f"GPU {device_id} has no parent_device_id")
        if gpu_index is None or not stripped_text(raw.get("gpu_uuid")):
            raise ValueError(f"GPU {device_id} has no stable index and UUID")
        if not stripped_text(raw.get("model")):
            raise ValueError(f"GPU {device_id} has no model")
        if monitor["kind"] or expected_gpu_count:
            raise ValueError(f"GPU {device_id} cannot define a server monitor")

    scope = _scope_fields(raw.get("use_scope", {"mode": "all"}), raw.get("scope_owner", ""))
    if parent_device_id and scope["scope_owner"]:
        raise ValueError("请在父设备设置使用范围")
    return {
        **scope,
        "schema": REGISTRY_SCHEMA,
        "device_id": device_id,
        "name": name,
        "description": stripped_text(raw.get("description")),
        "device_kind": device_kind,
        "lifecycle": stripped_text(raw.get("lifecycle")) or "active",
        "hostname": stripped_text(raw.get("hostname")),
        "location": stripped_text(raw.get("location")),
        "network": network,
        "access_methods": access_methods,
        "monitor": monitor,
        "parent_device_id": parent_device_id,
        "gpu_index": gpu_index,
        "gpu_uuid": stripped_text(raw.get("gpu_uuid")),
        "model": stripped_text(raw.get("model")),
        "created_at": stripped_text(raw.get("created_at")),
        "updated_at": stripped_text(raw.get("updated_at")),
    }


def _validate_registry(
    documents: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    records: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for document_id, raw in sorted(documents.items()):
        try:
            if not isinstance(raw, dict):
                raise ValueError(f"device registry {document_id} must contain an object")
            records.append(_normalize_record(raw, document_id))
        except Exception as exc:
            errors.append({"resource_id": document_id, "error": str(exc)[:1000]})

    by_id: dict[str, dict[str, Any]] = {}
    gpu_slots: set[tuple[str, int]] = set()
    gpu_uuids: set[str] = set()
    for record in records:
        device_id = record["device_id"]
        if device_id in by_id:
            errors.append(
                {
                    "resource_id": device_id,
                    "error": f"duplicate device_id: {device_id}",
                }
            )
            continue
        by_id[device_id] = record

    accepted: list[dict[str, Any]] = []
    for record in by_id.values():
        if record["device_kind"] != "gpu":
            accepted.append(record)
            continue
        parent_id = record["parent_device_id"]
        parent = by_id.get(parent_id)
        if not parent or parent["device_kind"] != "gpu_server":
            errors.append(
                {
                    "resource_id": record["device_id"],
                    "error": (
                        f"GPU {record['device_id']} has an invalid "
                        f"parent_device_id: {parent_id}"
                    ),
                }
            )
            continue
        slot = (parent_id, int(record["gpu_index"]))
        if slot in gpu_slots:
            errors.append(
                {
                    "resource_id": record["device_id"],
                    "error": f"duplicate GPU slot: {parent_id}/gpu/{slot[1]}",
                }
            )
            continue
        gpu_slots.add(slot)
        uuid_key = record["gpu_uuid"].casefold()
        if uuid_key in gpu_uuids:
            errors.append(
                {
                    "resource_id": record["device_id"],
                    "error": f"duplicate GPU UUID: {record['gpu_uuid']}",
                }
            )
            continue
        gpu_uuids.add(uuid_key)
        accepted.append(record)

    for server in (item for item in accepted if item["device_kind"] == "gpu_server"):
        child_count = sum(
            1
            for item in accepted
            if item["parent_device_id"] == server["device_id"]
        )
        expected = int(server["monitor"]["expected_gpu_count"])
        if child_count != expected:
            errors.append(
                {
                    "resource_id": server["device_id"],
                    "error": (
                        f"GPU server {server['device_id']} registers {child_count} "
                        f"GPUs; expected {expected}"
                    ),
                }
            )
    return accepted, errors


def scan_device_records() -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    return _validate_registry(device_store.documents())


def load_device_records() -> list[dict[str, Any]]:
    records, errors = scan_device_records()
    if errors:
        raise ValueError(errors[0]["error"])
    return records


def register_device(
    payload: dict[str, Any],
    *, actor: str = "",
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("device registration payload must be an object")
    name = stripped_text(payload.get("name"))
    device_kind = stripped_text(payload.get("device_kind")) or "device"
    if not name:
        raise ValueError("device name required")
    if not _KIND_RE.fullmatch(device_kind):
        raise ValueError("invalid device kind")
    if device_kind == "gpu":
        raise ValueError("Register GPUs together with their gpu_server inventory")
    allowed_fields = {
        "name", "description", "device_kind", "lifecycle", "hostname",
        "location", "primary_ip", "access_methods", "model", "use_scope",
    }
    if device_kind == "gpu_server":
        allowed_fields |= {"monitor", "gpus"}
    if set(payload) - allowed_fields:
        raise ValueError("device registration payload does not match current contract")
    scope = payload.get("use_scope", {"mode": "all"})
    user = _scope_user(actor) if scope != {"mode": "all"} else ""
    fields = _scope_fields(scope, user, check_members=True)
    gpus = payload.get("gpus", [])
    if device_kind == "gpu_server" and (not isinstance(gpus, list) or not gpus):
        raise ValueError("GPU server registration requires a nonempty gpus inventory")
    with device_store.writer() as writer:
        documents = writer.documents()
        records, errors = _validate_registry(documents)
        if errors:
            raise ValueError(errors[0]["error"])
        existing_ids = [str(item.get("device_id") or "") for item in records]
        device_id = _RESOURCE_SERVICE.new_id("device", existing_ids)
        now = utc_now_iso()
        record = {
            **fields,
            "schema": REGISTRY_SCHEMA,
            "device_id": device_id,
            "name": name,
            "description": stripped_text(payload.get("description")),
            "device_kind": device_kind,
            "lifecycle": stripped_text(payload.get("lifecycle")) or "active",
            "hostname": stripped_text(payload.get("hostname")),
            "location": stripped_text(payload.get("location")),
            "network": {
                "primary_ip": stripped_text(payload.get("primary_ip")),
                "mac_addresses": [],
            },
            "access_methods": _mapping(
                payload.get("access_methods"),
                field="access_methods",
            ),
            "monitor": {"kind": "", "expected_gpu_count": 0},
            "parent_device_id": "",
            "gpu_index": None,
            "gpu_uuid": "",
            "model": stripped_text(payload.get("model")),
            "created_at": now,
            "updated_at": now,
        }
        additions = {device_id: record}
        if device_kind == "gpu_server":
            record["monitor"] = {
                **_mapping(payload.get("monitor"), field="monitor"),
                "kind": "nvidia_smi", "expected_gpu_count": len(gpus),
            }
            for gpu in gpus:
                if not isinstance(gpu, dict) or set(gpu) != {"gpu_index", "gpu_uuid", "model"}:
                    raise ValueError("Each GPU requires gpu_index, gpu_uuid and model")
                child_id = _RESOURCE_SERVICE.new_id("device", [*existing_ids, *additions])
                additions[child_id] = {
                    "schema": REGISTRY_SCHEMA, "device_id": child_id,
                    "name": f"{name} GPU {gpu['gpu_index']}", "device_kind": "gpu",
                    "parent_device_id": device_id, "lifecycle": record["lifecycle"],
                    "created_at": now, "updated_at": now, **gpu,
                }
        normalized = _normalize_record(record, device_id)
        _records, errors = _validate_registry({**documents, **additions})
        if errors:
            raise ValueError(errors[0]["error"])
        for added_id, added in additions.items():
            writer.put(added_id, added)
    announce_registry_changes(DEVICE_COLLECTION, {key: "created" for key in additions}, resource_type="device")
    return {"id": device_id, **normalized}


def unregister_device(
    device_id: str,
) -> dict[str, Any]:
    clean_id = stripped_text(device_id)
    _RESOURCE_SERVICE.validate_id(clean_id, "device")
    with device_store.writer() as writer:
        records, errors = _validate_registry(writer.documents())
        if errors:
            raise ValueError(errors[0]["error"])
        record = next(
            (item for item in records if item["device_id"] == clean_id),
            None,
        )
        if record is None:
            raise KeyError(clean_id)
        if any(item.get("parent_device_id") == clean_id for item in records):
            raise ValueError("cannot unregister a device that still has child devices")
        writer.delete(clean_id)
        delete_device_ssh_password(clean_id)
    announce_registry_changes(DEVICE_COLLECTION, {clean_id: "deleted"}, resource_type="device")
    return {"id": clean_id, "unregistered": True, "name": record["name"]}


def update_device(device_id: str, changes: dict[str, Any], *, actor: str = "") -> dict[str, Any]:
    """Change a device's name or SSH registration without changing its identity."""
    _RESOURCE_SERVICE.validate_id(device_id, 'device')
    if not isinstance(changes, dict) or not changes or set(changes) - {'name', 'access_methods', 'use_scope'}:
        raise ValueError('Device update requires name, access_methods or use_scope')
    if 'name' in changes and (not isinstance(changes['name'], str) or not changes['name'].strip()):
        raise ValueError('Device name must be a nonempty string')
    with device_store.writer() as writer:
        documents = writer.documents()
        if device_id not in documents:
            raise KeyError(device_id)
        root = _scope_root(device_id, documents.get)
        if "use_scope" in changes or root.get("scope_owner"):
            if not _can_manage_scope(actor, root):
                raise PermissionError("只有设备使用范围的管理者可以修改此配置")
        if "use_scope" in changes:
            if root["device_id"] != device_id:
                raise ValueError("请在父设备设置使用范围")
            changes = {**changes, **_scope_fields(changes["use_scope"], _scope_user(actor), check_members=True)}
        record = {**documents[device_id], **copy.deepcopy(changes),
                  'updated_at': utc_now_iso()}
        normalized = _normalize_record(record, device_id)
        if all(documents[device_id].get(k) == v for k, v in changes.items()):
            return {'id': device_id, **normalized}
        _, errors = _validate_registry({**documents, device_id: record})
        if errors:
            raise ValueError(errors[0]['error'])
        writer.put(device_id, record)
    announce_registry_changes(DEVICE_COLLECTION, {device_id: 'updated'}, resource_type='device')
    return {'id': device_id, **normalized}


def ssh_access_for_record(record: dict[str, Any]) -> dict[str, Any]:
    """SSH configuration belongs to its device registration."""
    return copy.deepcopy((record.get('access_methods') or {}).get('ssh') or {})


def devices_for_ssh_names(names: set[str], port=None) -> list[str]:
    """Disambiguate tunnels sharing a host by the effective target port."""
    matched = []
    for record in load_device_records():
        ssh = ssh_access_for_record(record)
        alias = stripped_text(ssh.get("host"))
        if not alias:
            continue
        candidates = {alias.lower()}
        config = stripped_text(ssh.get("config_path"))
        resolved, config_port = _resolved_ssh_endpoint(alias, config)
        if resolved:
            candidates.add(resolved.lower())
        expected = ssh.get("port") or config_port
        if port and expected and int(expected) != port:
            continue
        if candidates & names:
            matched.append(record["device_id"])
    return matched


_RESOLVED_HOSTNAMES: dict[tuple[str, str, float], tuple[str, int | None]] = {}


def _resolved_ssh_endpoint(alias: str, config_path: str) -> tuple[str, int | None]:
    """Resolve HostName and Port together from the registered SSH profile."""
    try:
        mtime = Path(config_path).stat().st_mtime if config_path else 0.0
    except OSError:
        mtime = -1.0
    key = (alias, config_path, mtime)
    if key not in _RESOLVED_HOSTNAMES:
        command = [ssh_executable(needs_askpass=False), "-G"]
        if config_path and mtime >= 0:
            command += ["-F", config_path]
        try:
            output = subprocess.run([*command, "--", alias], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            output = ""
        values = dict(line.split(None, 1) for line in output.splitlines()
                      if line.startswith(("hostname ", "port ")) and len(line.split(None, 1)) == 2)
        port = values.get("port", "").strip()
        _RESOLVED_HOSTNAMES[key] = (values.get("hostname", "").strip(), int(port) if port.isdigit() else None)
    return _RESOLVED_HOSTNAMES[key]


def effective_ssh_access(
    device_id: str,
    *,
    secret_root: str | Path | None = None,
) -> dict[str, Any]:
    by_id = {item["device_id"]: item for item in load_device_records()}
    return _ssh_access_from_inventory(device_id, by_id, secret_root=secret_root)


def _ssh_access_from_inventory(device_id, by_id, *, secret_root=None):
    current = by_id.get(stripped_text(device_id))
    if current is None:
        raise KeyError(device_id)
    visited: set[str] = set()
    while current and current["device_id"] not in visited:
        visited.add(current["device_id"])
        ssh = ssh_access_for_record(current)
        if stripped_text(ssh.get("host")):
            via_resource_id = current["device_id"]
            return {
                **copy.deepcopy(ssh),
                "via_resource_id": via_resource_id,
                "credential_saved": has_device_ssh_password(
                    via_resource_id,
                    secret_root=secret_root,
                ),
            }
        current = by_id.get(stripped_text(current.get("parent_device_id")))
    raise ValueError("device has no SSH access method")


def managed_ssh_profile(device_id: str) -> Path | None:
    """Only instance-owned per-device profiles can delegate a remote shell."""
    return _managed_ssh_profile(device_id, None)


def _managed_ssh_profile(device_id: str, ssh: dict[str, Any] | None) -> Path | None:
    _RESOURCE_SERVICE.validate_id(device_id, "device")
    path = DEFAULT_DEVICE_SECRET_ROOT / f"{device_id}.ssh_config"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("Device SSH profile must be a private, backend-owned regular file")
    if ssh is None:
        ssh = effective_ssh_access(device_id)
    if ssh["via_resource_id"] == device_id and ssh.get("config_path") == str(path) and ssh.get("host") == "portal-device":
        return path
    return None


def allows_device_ssh(actor: str, device_id: str) -> bool:
    """Whether ``actor`` may use the device: the same question as RunDeviceCommand and AuthorizeSshHost."""
    from management_portal import permission_system

    return permission_system.allows(actor, "RunDeviceCommand", {"resource_id": device_id})


def managed_ssh_command(profile: Path) -> list[str]:
    return [ssh_executable(needs_askpass=False), "-F", str(profile), "--", "portal-device"]


def run_device_ssh(device_id: str, command: str) -> dict[str, Any]:
    from management_portal.resources import google_cloud_devices

    if not isinstance(command, str) or not command.strip() or len(command) > 8192:
        raise ValueError("Provide a remote command of 1 to 8192 characters")
    timeout = 30
    if google_cloud_devices.colab_session(device_id):
        timeout = google_cloud_devices.COLAB_SSH_COMMAND_TIMEOUT
        argv = google_cloud_devices.colab_ssh_command(device_id, command)
    else:
        profile = managed_ssh_profile(device_id)
        if profile is None:
            raise ValueError("Device has no managed SSH profile")
        argv = [*managed_ssh_command(profile), command]
    with tempfile.TemporaryFile() as output:
        try:
            completed = subprocess.run(
                argv, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"Device SSH command timed out after {timeout} seconds") from exc
        output.seek(0)
        data = output.read(32769)
    return {"exit_code": completed.returncode, "output": data[:32768].decode("utf-8", errors="replace"),
            "truncated": len(data) > 32768}


def test_ssh_connection(
    device_id: str,
    *,
    timeout_seconds: int = 15,
) -> dict[str, Any]:
    if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 45:
        raise ValueError("SSH timeout_seconds must be an integer from 1 to 45")
    from management_portal.resources import google_cloud_devices

    profile = managed_ssh_profile(device_id)
    if profile or google_cloud_devices.colab_session(device_id):
        command = ([*managed_ssh_command(profile), "true"] if profile
                   else google_cloud_devices.colab_ssh_command(device_id, "true"))
        started = time.monotonic()
        try:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout_seconds,
            )
            reachable = result.returncode == 0
            if reachable:
                message = "SSH 连接成功"
            elif profile:
                message = result.stderr.decode(errors="replace").strip()[-300:] or f"SSH 退出码 {result.returncode}"
            else:
                message = "无法连接 Colab。请检查指定会话是否正在运行。"
        except subprocess.TimeoutExpired:
            reachable, message = False, f"SSH 连接在 {timeout_seconds} 秒后超时"
        except (OSError, ValueError):
            reachable, message = False, "SSH 配置不可用。"
        return {
            "resource_id": device_id, "via_resource_id": device_id, "reachable": reachable,
            "latency_ms": round((time.monotonic() - started) * 1000), "message": message, "tested_at": utc_now_iso(),
        }
    ssh = effective_ssh_access(
        device_id,
    )
    timeout = timeout_seconds
    via_resource_id = str(ssh["via_resource_id"])
    password_path = _device_password_path(via_resource_id)
    use_password = bool(ssh["credential_saved"])
    command = [ssh_executable(needs_askpass=use_password)]
    config_path = stripped_text(ssh.get("config_path"))
    if config_path:
        command.extend(["-F", str(Path(config_path).expanduser())])
    command.extend(
        [
            "-o",
            f"BatchMode={'no' if use_password else 'yes'}",
            "-o",
            f"ConnectTimeout={timeout}",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-o",
            "ConnectionAttempts=1",
            "-o",
            "NumberOfPasswordPrompts=1",
        ]
    )
    ssh_port = ssh.get("port")
    if ssh_port:
        command.extend(["-p", str(ssh_port)])
    identity_file = stripped_text(ssh.get("identity_file"))
    if identity_file:
        command.extend(["-i", str(Path(identity_file).expanduser())])
    ssh_host = stripped_text(ssh.get("host"))
    ssh_user = stripped_text(ssh.get("user"))
    target = f"{ssh_user}@{ssh_host}" if ssh_user else ssh_host
    started = time.monotonic()
    run_options: dict[str, Any] = {}
    if use_password:
        environment = os.environ.copy()
        environment.update(
            {
                "DISPLAY": environment.get("DISPLAY") or "tfi-portal",
                "SSH_ASKPASS_REQUIRE": "force",
                "SSH_ASKPASS": str(Path(__file__).resolve().parents[1] / "ssh_askpass_secret_file.sh"),
            }
        )
        mirror_product_env(environment, "PORTAL_SSH_PASSWORD_FILE", str(password_path))
        mirror_product_env(environment, "PORTAL_PYTHON", sys.executable)
        run_options = {"env": environment, "stdin": subprocess.DEVNULL}
    try:
        completed = subprocess.run(
            [*command, "--", target, "exit 0"],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout + 6,
            **run_options,
        )
        reachable = completed.returncode == 0
        message = (
            "SSH 连接成功"
            if reachable
            else stripped_text(completed.stderr).splitlines()[-1][:300]
            if stripped_text(completed.stderr)
            else f"SSH 退出码 {completed.returncode}"
        )
    except subprocess.TimeoutExpired:
        reachable = False
        message = f"SSH 连接在 {timeout} 秒后超时"
    except OSError as exc:
        reachable = False
        message = str(exc)
    return {
        "resource_id": stripped_text(device_id),
        "via_resource_id": via_resource_id,
        "reachable": reachable,
        "latency_ms": round((time.monotonic() - started) * 1000),
        "message": message,
        "tested_at": utc_now_iso(),
    }


def gpu_children(
    parent_device_id: str,
    *,
    records: Iterable[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    source = list(records) if records is not None else load_device_records()
    return sorted(
        [
            record
            for record in source
            if record["device_kind"] == "gpu"
            and record["parent_device_id"] == parent_device_id
        ],
        key=lambda record: int(record["gpu_index"]),
    )


def _empty_status_store() -> dict[str, Any]:
    return {"schema": STATUS_SCHEMA, "updated_at": "", "servers": {}}


def _read_status_store(status_path: str | Path | None = None) -> dict[str, Any]:
    path = Path(status_path or DEFAULT_STATUS_PATH).expanduser()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _empty_status_store()
    if not isinstance(payload, dict):
        return _empty_status_store()
    servers = payload.get("servers")
    if not isinstance(servers, dict):
        return _empty_status_store()
    return {
        "schema": STATUS_SCHEMA,
        "updated_at": stripped_text(payload.get("updated_at")),
        "servers": copy.deepcopy(servers),
    }


def cached_gpu_server_status(
    device_id: str,
    *,
    status_path: str | Path | None = None,
) -> dict[str, Any] | None:
    clean_id = stripped_text(device_id)
    _RESOURCE_SERVICE.validate_id(clean_id, "device")
    store = _read_status_store(status_path)
    entry = store["servers"].get(clean_id)
    if not isinstance(entry, dict) or not isinstance(entry.get("payload"), dict):
        return None
    return copy.deepcopy(entry["payload"])


def store_gpu_server_status(
    device_id: str,
    payload: dict[str, Any],
    *,
    status_path: str | Path | None = None,
) -> dict[str, Any]:
    clean_id = stripped_text(device_id)
    _RESOURCE_SERVICE.validate_id(clean_id, "device")
    if not isinstance(payload, dict):
        raise ValueError("GPU server status must be an object")
    stored = copy.deepcopy(payload)
    if stripped_text(stored.get("device_id")) != clean_id:
        raise ValueError("GPU server status device_id does not match its cache key")
    path = Path(status_path or DEFAULT_STATUS_PATH).expanduser()
    now = time.time()
    with _STATUS_LOCK:
        store = _read_status_store(path)
        store["updated_at"] = utc_now_iso()
        store["servers"][clean_id] = {
            "stored_at": now,
            "stored_at_iso": utc_now_iso(),
            "payload": stored,
        }
        from management_common.file.retention import cache_file
        from management_common.directory.cleanup_store import DirectoryPendingCleanup
        try:
            with cache_file(path, group='devices'):
                atomic_replace_json(path, store, sort_keys=False)
        except DirectoryPendingCleanup:
            pass
    return stored


def load_device_observations(
    status_path: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    store = _read_status_store(status_path)
    observations: dict[str, dict[str, Any]] = {}
    for server_id, entry in store["servers"].items():
        if not isinstance(entry, dict) or not isinstance(entry.get("payload"), dict):
            continue
        payload = copy.deepcopy(entry["payload"])
        if stripped_text(payload.get("device_id")) != server_id:
            continue
        observations[server_id] = payload
        for gpu in payload.get("gpus") if isinstance(payload.get("gpus"), list) else []:
            if not isinstance(gpu, dict):
                continue
            gpu_id = stripped_text(gpu.get("device_id"))
            if not _RESOURCE_SERVICE.is_valid_id(gpu_id, "device"):
                continue
            observations[gpu_id] = copy.deepcopy(gpu)
    return observations


def resolve_device_address(
    address: str,
    *,
    status_path: str | Path | None = None,
    actor: str = "",
) -> dict[str, Any]:
    parsed = _RESOURCE_SERVICE.parse_address(address)
    if parsed.resource_type != "device":
        raise ValueError(f"not a device address: {address}")
    records = load_device_records()
    by_id = {record["device_id"]: record for record in records}
    root = by_id.get(parsed.root_id)
    if root is None:
        raise KeyError(parsed.root_id)

    target = root
    if parsed.suffix:
        if (
            len(parsed.suffix) != 2
            or parsed.suffix[0] != "gpu"
            or not parsed.suffix[1].isdigit()
            or str(int(parsed.suffix[1])) != parsed.suffix[1]
            or root["device_kind"] != "gpu_server"
        ):
            raise ValueError(f"unsupported nested device address: {parsed.value}")
        gpu_index = int(parsed.suffix[1])
        target = next(
            (
                record
                for record in gpu_children(root["device_id"], records=records)
                if int(record["gpu_index"]) == gpu_index
            ),
            None,
        )
        if target is None:
            raise KeyError(parsed.value)

    observations = load_device_observations(status_path)
    target_id = target["device_id"]
    try:
        # Resolve parent access against the inventory that selected the GPU.
        access_methods = {"ssh": _ssh_access_from_inventory(target_id, by_id)}
        if actor and _managed_ssh_profile(target_id, access_methods["ssh"]):
            access_methods["ssh"]["can_open_terminal"] = allows_device_ssh(actor, target_id)
    except ValueError:
        access_methods = {}
    from management_portal.resources import google_cloud_devices

    if (session := google_cloud_devices.colab_session(target_id)):
        access_methods["ssh"] = {"transport": "colab", "session": session, "via_resource_id": target_id}
    resolved_device = copy.deepcopy(target)
    resolved_device.pop("access_methods", None)
    scope_root = _scope_root(target_id, by_id.get)
    manage_scope = bool(actor and not target.get("parent_device_id") and _can_manage_scope(actor, scope_root))
    in_scope = _in_scope(actor, scope_root)
    if not in_scope:
        access_methods = {}
    elif scope_root.get("scope_owner") and "ssh" in access_methods:
        access_methods["ssh"]["can_manage_credential"] = _can_manage_scope(actor, scope_root)
    effective_scope = scope_root.get("use_scope", {"mode": "all"})
    resolved_device["use_scope"] = effective_scope if manage_scope else {"mode": effective_scope["mode"]}
    resolved_device["scope_owner"] = scope_root.get("scope_owner", "")
    skills = read_site_config().get("deployment", {}).get("device_kind_skills", {})
    skill = skills.get(target["device_kind"]) if isinstance(skills, dict) else None
    if isinstance(skill, str) and skill.strip():
        resolved_device["operation_skill"] = skill.strip()
    return {
        "schema": "tfi.resource_resolution",
        "address": parsed.value,
        "root_id": parsed.root_id,
        "resource_type": "device",
        "target_kind": "device",
        "record": resolved_device,
        "device_id": target_id,
        "can_manage_scope": manage_scope,
        "in_use_scope": in_scope,
        "observation": observations.get(target_id, {}),
        "access_methods": access_methods,
        "portal_url": portal_url_for_address(target_id, "device"),
        "resolved_path": "",
        "exists": True,
    }
