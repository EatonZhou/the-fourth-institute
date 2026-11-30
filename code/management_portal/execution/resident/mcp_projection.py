"""Build an ephemeral provider configuration from the Resident's selected Tool records."""
from __future__ import annotations

from management_common.canonical_json import canonical_json_digest
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from threading import Lock

from management_portal import permission_system
from management_portal.resources import get_resource_service, tool_store
from management_portal.resources.errors import ResourceServiceUnavailable
from management_portal.tools.tool_mounts import validate_mcp_connection
from ..harness.capabilities import NATIVE_MCP
from ..providers.catalog import AGENT_PROVIDERS

# Entries are scoped to the actor, Tool revision and credential address. A
# confirmed denial or removal discards the value even if the store later goes offline.
_credentials = OrderedDict()
_cache_lock = Lock()
# Serialize rotation and revocation of the same projection without holding a
# global lock across Resource RPCs. The number of locks stays bounded.
_revision_locks = tuple(Lock() for _ in range(64))


_turn_projection = ContextVar("native_mcp_projection", default=None)


@contextmanager
def turn_projection():
    """Reuse assembly's authorized configuration for this single adapter attempt."""
    cache = {}
    token = _turn_projection.set(cache)
    try:
        yield
    finally:
        cache.clear()
        _turn_projection.reset(token)


def _digest(value):
    return canonical_json_digest(value, ensure_ascii=True)


def _version(metadata):
    if metadata.get("content_mtime_ns") is not None:
        return (metadata["content_mtime_ns"], metadata.get("content_size"))
    if metadata.get("file_reference"):
        return None  # A folder revision does not identify its file contents.
    return metadata.get("version", (metadata.get("record") or {}).get("version"))


def _credential(service, actor, address, previous):
    if not permission_system.allows(actor, "ReadResource", {"address": address}):
        raise PermissionError("Resident cannot read this credential")
    metadata = service.resolve(address, actor=actor)
    if metadata.get("exists") is False:
        raise FileNotFoundError
    version = _version(metadata)
    if previous and version is not None and previous[0] == version:
        return previous
    data, _, current = service.read_content(address, actor=actor)
    value = data.decode("utf-8")
    if not value or "\x00" in value:
        raise ValueError("invalid credential")
    return _version(current), value


def _resolve_transport(actor, revision, transport):
    references = {reference["ref"] for field in ("env", "headers")
                  for reference in transport.get(field, {}).values()}
    if not references:
        return False
    with _revision_locks[hash(revision) % len(_revision_locks)]:
        with _cache_lock:
            previous = _credentials.get(revision, {})
        current = {}
        unavailable = False
        try:
            service = get_resource_service()
            for address in sorted(references):
                try:
                    current[address] = _credential(service, actor, address, previous.get(address))
                except (ResourceServiceUnavailable, ConnectionError, TimeoutError):
                    unavailable = True
            if unavailable:
                if not previous:
                    raise ResourceServiceUnavailable("Credential store unavailable")
                # If only half of a credential pair rotated, keep the previous
                # complete configuration until every reference is readable.
                current = previous
            for field in ("env", "headers"):
                for name, reference in transport.get(field, {}).items():
                    value = current[reference["ref"]][1]
                    if field == "headers" and any(ord(c) < 32 or ord(c) > 126 for c in value):
                        raise ValueError("invalid credential header")
                    transport[field][name] = value
        except Exception:
            with _cache_lock:
                _credentials.pop(revision, None)
            raise
        with _cache_lock:
            _credentials[revision] = current
            _credentials.move_to_end(revision)
            if len(_credentials) > 512:
                _credentials.popitem(last=False)
        return unavailable


def projected_mcp(resident_id, provider, runtime_options, *, records=None):
    """Only servers may contain secrets. Only fingerprint and observations may be recorded."""
    settings = runtime_options.get("runtime_settings") or {}
    selected = {item["ref"]: item for item in (settings.get("capability_config") or {}).get("tools", [])
                if item.get("enabled", True)}
    # A direct session command does not go through turn assembly. Use its actual
    # settings and resolve mount types in the same batch as the connection docs.
    assembled = "native_mcp_refs" in runtime_options
    refs = runtime_options.get("native_mcp_refs", selected)
    result = {"servers": [], "fingerprint": "", "observations": []}
    if not refs:
        return result
    if not resident_id or not resident_id.startswith("resident_"):
        raise ValueError("native MCP needs the executing Resident")
    adapter = AGENT_PROVIDERS.declaration(provider)
    refs = sorted(set(refs))
    cache = _turn_projection.get()
    key = (resident_id, provider, tuple((ref, bool(selected.get(ref, {}).get("required"))) for ref in refs))
    if cache is not None and key in cache:
        return deepcopy(cache[key])
    if adapter is None or NATIVE_MCP not in adapter.harness_capabilities():
        result["observations"] = [
            {"ref": ref, "observation": "unknown", "reason": "provider_mcp_unsupported"} for ref in refs
        ]
        return result
    try:
        if records is None:
            records = tool_store.get_tools(refs)
    except (ResourceServiceUnavailable, ConnectionError, TimeoutError):
        result["observations"] = [
            {"ref": ref, "observation": "unknown", "reason": "tool_unavailable"} for ref in refs
        ]
        return result
    digests = []
    for ref in refs:
        reason = "invalid_connection"
        try:
            record = records[ref]
            mount = record.get("mount") or {}
            if not assembled and mount.get("type") != "mcp":
                continue
            if mount["type"] != "mcp":
                raise ValueError("expected MCP mount")
            doc = validate_mcp_connection(mount["connection"])
            transport = deepcopy(doc["transport"])
            revision = (resident_id, ref, record["version"], _digest(doc))
            reason = "credential_unavailable"
            stale = _resolve_transport(resident_id, revision, transport)
            server = {"ref": ref, "name": record["name"], "required": bool(selected.get(ref, {}).get("required")),
                      "transport": transport, "startup_timeout_seconds": doc.get("startup_timeout_seconds", 120)}
            if "tool_timeout_seconds" in doc:
                server["tool_timeout_seconds"] = doc["tool_timeout_seconds"]
            result["servers"].append(server)
            digests.append(_digest([ref, doc, server]))
            if not stale:
                continue
        except InterruptedError:
            raise
        except (ValueError, LookupError, OSError, ResourceServiceUnavailable):
            pass
        result["observations"].append({"ref": ref, "observation": "unknown", "reason": reason})
    if digests:
        result["fingerprint"] = _digest(digests)
    if cache is not None:
        cache[key] = deepcopy(result)
    return result
