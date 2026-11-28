"""Resident-selected MCP tools backed by authenticated ResourceService documents.

The only supported connection schema is tfi.mcp-connection.v1. Required fields:
schema, protocol_version=2025-06-18, transport. timeout_seconds defaults to 30
(0.05..120), for one entire discovery or invocation including negotiation.

transport is one of:
  {type: stdio, command: absolute executable, args: [str],
   env_allowlist: [environment variable name], env: {name: {ref: resource}}}
  {type: streamable_http, url: HTTPS or loopback HTTP endpoint,
   headers: {header-name: {ref: credential resource}}}
Only those fields are accepted. Credential content is raw UTF-8, never logged.
No shell, inherited environment outside the allowlist, HTTP redirects, proxy
inheritance, URL credentials/query, implicit prompts/resources, remote JSON
Schema references, sampling, elicitation, or old HTTP+SSE transport.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import os
import re
from typing import Callable
from urllib.parse import quote

import jsonschema

from management_portal.resources import get_resource_service
from management_portal.tool_mounts import MountValidationError, validate_mcp_connection
from .harness import HarnessTool, current_tool_call_id
from .resident_mcp_transport import MCPError, connect, decode, encode

_MAX_DOCUMENT = 128 * 1024


def _text(value, max_length=4096):
    return isinstance(value, str) and bool(value) and len(value) <= max_length and not any(ord(c) < 32 for c in value)


def _read(ref: str, caller: str) -> bytes:
    try:
        content, _, _ = get_resource_service().read_content(ref, actor=caller, max_bytes=_MAX_DOCUMENT)
        content = bytes(content)
        if len(content) > _MAX_DOCUMENT:
            raise MCPError("resource_too_large")
        return content
    except MCPError:
        raise
    except PermissionError:
        raise MCPError("access_denied") from None
    except (FileNotFoundError, KeyError):
        raise MCPError("resource_missing", status="missing") from None
    except Exception:
        raise MCPError("resource_unavailable", status="unknown") from None


def _document(ref, caller):
    doc = decode(_read(ref, caller))
    try:
        if ref.startswith("tool_"):
            if (not isinstance(doc, dict) or doc.get("resource_id") != ref
                    or doc.get("resource_type") != "tool"):
                raise MCPError("tool_identity_mismatch")
            from management_portal.tool_mounts import validate_mount
            mount = validate_mount(doc.get("mount"))
            if not mount or mount["type"] != "mcp":
                raise MCPError("mcp_mount_missing", status="missing")
            doc = mount["connection"]
        return validate_mcp_connection(doc)
    except MountValidationError as exc:
        raise MCPError(str(exc)) from None


def _credentials(doc, caller):
    transport = doc["transport"]
    env = {name: os.environ[name] for name in transport.get("env_allowlist", []) if name in os.environ}
    headers, secrets = {}, []
    for name, reference in transport.get("env", transport.get("headers", {})).items():
        try:
            value = _read(reference["ref"], caller).decode("utf-8")
        except UnicodeError:
            raise MCPError("invalid_credential") from None
        if not value or "\0" in value or (transport["type"] == "streamable_http" and any(ord(c) < 32 or ord(c) > 126 for c in value)):
            raise MCPError("invalid_credential")
        (env if transport["type"] == "stdio" else headers)[name] = value
        secrets.append(value)
    return env, headers, secrets


def _no_secret(value, secrets):
    rendered = encode(value)
    if any(encode(secret)[1:-1] in rendered for secret in secrets):
        raise MCPError("credential_exposure")


def _schema(schema):
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise MCPError("invalid_tool_schema")
    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"$ref", "$dynamicRef", "$recursiveRef"} and (not isinstance(item, str) or not item.startswith("#")):
                    raise MCPError("unsupported_schema_ref")
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(schema)
    try:
        validator = (jsonschema.validators.validator_for(schema, default=None)
                     if "$schema" in schema else jsonschema.Draft202012Validator)
        if validator is None:
            raise MCPError("unsupported_schema_dialect")
        validator.check_schema(schema)
        return validator(schema)
    except jsonschema.exceptions.SchemaError:
        raise MCPError("invalid_tool_schema") from None


async def _directory(connection):
    directory, cursors, params = {}, set(), {}
    for _ in range(32):
        result = await connection.request("tools/list", params)
        items = result.get("tools")
        if not isinstance(items, list) or len(items) + len(directory) > 1024:
            raise MCPError("invalid_directory")
        for item in items:
            if not isinstance(item, dict) or not _text(item.get("name"), 128):
                raise MCPError("invalid_tool")
            name = item["name"]
            if name in directory:
                raise MCPError("duplicate_tool")
            directory[name] = item
        cursor = result.get("nextCursor")
        if cursor is None:
            return directory
        if not _text(cursor) or cursor in cursors:
            raise MCPError("invalid_cursor")
        cursors.add(cursor)
        params = {"cursor": cursor}
    raise MCPError("directory_limit")


def _run(factory):
    # Harness handlers are synchronous, including when a provider calls them on
    # its asyncio loop. Each operation owns its loop and never shares a client.
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="resident-mcp") as pool:
        return pool.submit(lambda: asyncio.run(factory())).result()


def _discover(document, caller, is_cancelled=None):
    env, headers, secrets = _credentials(document, caller)
    async def discover():
        async with connect(document, env=env, headers=headers, is_cancelled=is_cancelled) as connection:
            return await _directory(connection)
    return _run(discover), secrets


def discover_mcp_directory(ref, *, caller, is_cancelled=None):
    """Explicit setup discovery; never select tools, call tools, or persist observations."""
    document = _document(ref, caller)
    directory, secrets = _discover(document, caller, is_cancelled)
    tools = []
    for item in directory.values():
        _schema(item.get('inputSchema'))
        if item.get('outputSchema') is not None:
            _schema(item['outputSchema'])
        if not isinstance(item.get('description', ''), str):
            raise MCPError('invalid_tool')
        _no_secret(item, secrets)
        tools.append(copy.deepcopy({k: v for k, v in item.items()
            if k in {'name', 'description', 'inputSchema', 'outputSchema', 'annotations'}}))
    return {'ref': ref, 'title': ref, 'transport_type': document['transport']['type'], 'tools': tools}


def _digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _expected_dependency(dependencies, ref, names):
    expected = dependencies.get(ref)
    if expected is None:
        raise MCPError("recovery_dependency_missing")
    if (not isinstance(expected, dict) or set(expected) != {"connection_digest", "tools"}
            or not isinstance(expected["tools"], dict)):
        raise MCPError("invalid_recovery_dependencies")
    digests = [expected["connection_digest"], *expected["tools"].values()]
    if (any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value) for value in digests)
            or any(not _text(name, 128) for name in expected["tools"])):
        raise MCPError("invalid_recovery_dependencies")
    if not set(names) <= set(expected["tools"]):
        raise MCPError("recovery_dependency_missing")
    return expected


def materialize_mcp_tools(selections, *, caller: str, execution_id: str,
                          is_cancelled: Callable[[], bool] | None = None,
                          expected_dependencies: dict[str, dict] | None = None):
    """Discover selected schemas, returning tools and non-secret observations.

    Discovery failures become observations for both optional and required mounts. The handler captures caller and
    execution; caller-looking keys in tool arguments have no authority.
    An omitted or empty tools list selects nothing, including for required refs.
    On recovery, expected_dependencies freezes connection documents and entire
    tools/list items. Any selected recovery failure is fatal, even if optional.
    Digests use canonical JSON; connection defaults are applied before hashing.
    Credential contents are never included, only their references.
    """
    if not isinstance(caller, str) or not re.fullmatch(r"resident_[a-z0-9_]+", caller) or not execution_id:
        raise MCPError("invalid_execution_identity")
    if expected_dependencies is not None and not isinstance(expected_dependencies, dict):
        raise MCPError("invalid_recovery_dependencies")
    expected_dependencies = copy.deepcopy(expected_dependencies)
    tools, observations, seen = [], [], set()
    for selection in selections:
        if not isinstance(selection, dict) or set(selection) - {"ref", "enabled", "required", "tools"}:
            raise MCPError("invalid_selection")
        ref = selection.get("ref")
        enabled, required = selection.get("enabled", True), selection.get("required", False)
        names = selection.get("tools", [])
        if (not _text(ref, 512) or ref in seen or type(enabled) is not bool or type(required) is not bool
                or (required and not enabled) or not isinstance(names, list)
                or any(not _text(name, 128) for name in names) or len(names) != len(set(names))):
            raise MCPError("invalid_selection")
        seen.add(ref)
        base = {"ref": ref, "source": "mcp", "required": required, "delivery": "not_sent"}
        if not enabled or names == []:
            reason = "disabled" if not enabled else "unselected"
            observations.append({**base, "status": reason, "observation": "unknown", "reason": reason})
            continue
        try:
            if is_cancelled and is_cancelled():
                raise InterruptedError("MCP execution cancelled")
            expected = (_expected_dependency(expected_dependencies, ref, names)
                        if expected_dependencies is not None else None)
            doc = _document(ref, caller)
            connection_digest = _digest(doc)
            if expected is not None and connection_digest != expected["connection_digest"]:
                raise MCPError("recovery_connection_changed")
            directory, secrets = _discover(doc, caller, is_cancelled)
            selected = sorted(names)
            staged_tools, staged_observations = [], []
            for name in selected:
                if expected is not None and (name not in directory
                        or _digest(directory[name]) != expected["tools"][name]):
                    raise MCPError("recovery_tool_changed")
                if name not in directory:
                    staged_observations.append({**base, "local_name": name, "status": "missing",
                        "observation": "missing", "reason": "tool_missing"})
                    continue
                item = directory[name]
                _schema(item.get("inputSchema"))
                if item.get("outputSchema") is not None:
                    _schema(item["outputSchema"])
                if not isinstance(item.get("description", ""), str):
                    raise MCPError("invalid_tool")
                _no_secret(item, secrets)
                alias = "mcp_" + hashlib.sha256(encode([ref, name]).encode()).hexdigest()[:60]
                handler = _handler(ref, doc, item, caller, execution_id, is_cancelled)
                staged_tools.append(HarnessTool(alias, item.get("description", ""),
                    copy.deepcopy(item["inputSchema"]), handler,
                    capability_ref=ref if ref.startswith("tool_") else f"mcp:{ref}#{quote(name, safe='')}",
                    connection_ref=ref, local_name=name))
                staged_observations.append({**base, "local_name": name, "name": alias,
                    "status": "discovered", "observation": "found", "reason": "tools_list_received",
                    "schema_hash": _digest(item["inputSchema"]),
                    "connection_digest": connection_digest, "tool_digest": _digest(item)})
            tools.extend(staged_tools)
            observations.extend(staged_observations)
        except MCPError as exc:
            if expected_dependencies is not None:
                raise
            observations.append({**base, "status": exc.status, "reason": exc.reason,
                "observation": "missing" if exc.status == "missing" else "unknown"})
    return tuple(tools), observations


def _handler(ref, document, item, caller, execution_id, is_cancelled):
    snapshot, tool_snapshot = encode(document), encode(item)
    local_name, input_schema = item["name"], copy.deepcopy(item["inputSchema"])
    validator = _schema(input_schema)

    def handler(arguments):
        if is_cancelled and is_cancelled():
            raise InterruptedError("MCP execution cancelled")
        # No tool argument can change caller, execution_id, ref or local_name.
        current = _document(ref, caller)
        if encode(current) != snapshot:
            raise MCPError("connection_changed")
        if not isinstance(arguments, dict):
            raise MCPError("invalid_arguments")
        try:
            validator.validate(arguments)
        except Exception:
            raise MCPError("invalid_arguments") from None
        env, headers, secrets = _credentials(current, caller)
        provenance = {"tfi/resident_id": caller, "tfi/execution_id": execution_id,
                      "tfi/tool_call_id": current_tool_call_id()}

        async def invoke():
            async with connect(current, env=env, headers=headers, is_cancelled=is_cancelled) as connection:
                directory = await _directory(connection)
                if local_name not in directory or encode(directory[local_name]) != tool_snapshot:
                    raise MCPError("tool_changed")
                result = await connection.request("tools/call", {"name": local_name,
                    "arguments": arguments, "_meta": provenance})
                if not isinstance(result.get("content"), list) or type(result.get("isError", False)) is not bool:
                    raise MCPError("invalid_tool_result")
                _no_secret(result, secrets)
                return encode(result)
        return _run(invoke)
    return handler
