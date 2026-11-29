"""Mount validation shared by Tool registration and runtime adapters.

This module performs no network requests and never reads credential content.
"""
from __future__ import annotations

import copy
import ipaddress
import os
import re
from urllib.parse import urlsplit

class MountValidationError(ValueError):
    """A mount cannot be interpreted by the selected adapter."""


_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_RESERVED_HEADERS = {"host", "content-length", "connection", "transfer-encoding", "accept",
                     "content-type", "mcp-session-id", "mcp-protocol-version", "origin"}


def _text(value, max_length=4096):
    return isinstance(value, str) and bool(value) and len(value) <= max_length and not any(ord(c) < 32 for c in value)

def _keys(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or not set(required) <= set(value):
        raise MountValidationError("invalid_connection")

def _ref(value):
    _keys(value, {"ref"}, {"ref"})
    if not _text(value["ref"], 512):
        raise MountValidationError("invalid_connection")

def validate_mcp_connection(document):
    doc = copy.deepcopy(document)
    _keys(doc, {"schema", "protocol_version", "timeout_seconds", "transport"},
          {"transport"})
    timeout = doc.setdefault("timeout_seconds", 30)
    if type(timeout) not in (float, int) or not 0.05 <= timeout <= 120:
        raise MountValidationError("invalid_connection")
    transport = doc["transport"]
    if not isinstance(transport, dict):
        raise MountValidationError("invalid_connection")
    if transport.get("type") == "stdio":
        _keys(transport, {"type", "command", "args", "env_allowlist", "env"}, {"type", "command"})
        command = transport["command"]
        if not _text(command) or not os.path.isabs(command):
            raise MountValidationError("invalid_connection")
        args = transport.get("args", [])
        allowlist = transport.get("env_allowlist", [])
        if not isinstance(args, list) or len(args) > 128 or any(not isinstance(a, str) or "\0" in a for a in args):
            raise MountValidationError("invalid_connection")
        if not isinstance(allowlist, list) or any(not isinstance(k, str) or not _NAME.fullmatch(k) for k in allowlist):
            raise MountValidationError("invalid_connection")
        refs = transport.get("env", {})
        if not isinstance(refs, dict) or any(not _NAME.fullmatch(k) for k in refs):
            raise MountValidationError("invalid_connection")
    elif transport.get("type") == "streamable_http":
        _keys(transport, {"type", "url", "headers"}, {"type", "url"})
        if not _text(transport["url"]):
            raise MountValidationError("invalid_connection")
        try:
            url = urlsplit(transport["url"])
            loopback = url.hostname == "localhost"
            if not loopback:
                try:
                    loopback = ipaddress.ip_address(url.hostname or "").is_loopback
                except ValueError:
                    pass
            if not url.hostname or url.username or url.password or url.query or url.fragment or (
                    url.scheme != "https" and not (url.scheme == "http" and loopback)):
                raise ValueError()
            _ = url.port
        except ValueError:
            raise MountValidationError("invalid_connection") from None
        refs = transport.get("headers", {})
        if (not isinstance(refs, dict) or any(not _HEADER.fullmatch(k) or k.lower() in _RESERVED_HEADERS for k in refs)
                or len({k.lower() for k in refs}) != len(refs)):
            raise MountValidationError("invalid_connection")
    else:
        raise MountValidationError("unsupported_transport")
    for value in refs.values():
        _ref(value)
    return doc


BUILTIN_MODULES = frozenset({"paper", "pulse", "telepus", "hatg_instruction"})


def builtin_modules():
    from .tool_contracts import tool_declarations
    return BUILTIN_MODULES.union(d.tool for d in tool_declarations().values())


def valid_tool_name(name):
    return (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_]{1,20}", name) is not None
            and "__" not in name and name != "portal"
            and not name.startswith("ptl") and name not in builtin_modules())


def validate_mount(mount):
    """Return a detached normalized mount; null removes the optional mount."""
    if mount is None:
        return None
    if not isinstance(mount, dict):
        raise MountValidationError("invalid_mount")
    if mount.get("type") == "builtin":
        _keys(mount, {"type", "name"}, {"type", "name"})
        if not isinstance(mount["name"], str) or mount["name"] not in builtin_modules():
            raise MountValidationError("unknown_builtin_module")
        return copy.deepcopy(mount)
    if mount.get("type") == "mcp":
        _keys(mount, {"type", "connection"}, {"type", "connection"})
        return {"type": "mcp", "connection": validate_mcp_connection(mount["connection"])}
    raise MountValidationError("unsupported_mount")
