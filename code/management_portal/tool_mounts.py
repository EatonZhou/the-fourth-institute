"""Mount validation shared by Tool registration and runtime adapters.

This module performs no network requests and never reads credential content.
"""
from __future__ import annotations

import copy
import math
import re
from urllib.parse import urlsplit

class MountValidationError(ValueError):
    """A mount cannot be interpreted by the selected adapter."""


_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HEADER = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
def _text(value):
    return isinstance(value, str) and bool(value) and not any(ord(c) < 32 for c in value)


def _keys(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or not set(required) <= set(value):
        raise MountValidationError("invalid_connection")

def _ref(value):
    _keys(value, {"ref"}, {"ref"})
    if not _text(value["ref"]):
        raise MountValidationError("invalid_connection")

def validate_mcp_connection(document):
    doc = copy.deepcopy(document)
    _keys(doc, {"schema", "tool_timeout_seconds", "startup_timeout_seconds", "transport"},
          {"transport"})
    for field in ("tool_timeout_seconds", "startup_timeout_seconds"):
        if field in doc:
            timeout = doc[field]
            if type(timeout) not in (float, int) or (isinstance(timeout, float) and not math.isfinite(timeout)) or timeout <= 0:
                raise MountValidationError("invalid_connection")
    transport = doc["transport"]
    if not isinstance(transport, dict):
        raise MountValidationError("invalid_connection")
    if transport.get("type") == "stdio":
        _keys(transport, {"type", "command", "args", "env", "cwd"}, {"type", "command"})
        command = transport["command"]
        if not _text(command):
            raise MountValidationError("invalid_connection")
        args = transport.get("args", [])
        if not isinstance(args, list) or any(not isinstance(a, str) or "\0" in a for a in args):
            raise MountValidationError("invalid_connection")
        if "cwd" in transport and not _text(transport["cwd"]):
            raise MountValidationError("invalid_connection")
        refs = transport.get("env", {})
        if not isinstance(refs, dict) or any(not isinstance(k, str) or not _NAME.fullmatch(k) for k in refs):
            raise MountValidationError("invalid_connection")
    elif transport.get("type") == "streamable_http":
        _keys(transport, {"type", "url", "headers"}, {"type", "url"})
        if not _text(transport["url"]):
            raise MountValidationError("invalid_connection")
        try:
            url = urlsplit(transport["url"])
            if (not url.hostname or url.username is not None or url.password is not None
                    or "?" in transport["url"] or "#" in transport["url"]
                    or url.scheme not in {"http", "https"}):
                raise ValueError()
            _ = url.port
        except ValueError:
            raise MountValidationError("invalid_connection") from None
        refs = transport.get("headers", {})
        if (not isinstance(refs, dict) or any(not isinstance(k, str) or not _HEADER.fullmatch(k) for k in refs)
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
