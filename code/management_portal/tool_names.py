"""Provider-facing names for Portal tools."""
from __future__ import annotations

import hashlib
import json
import re

MAX_FUNCTION_NAME = 48
_VALID = re.compile(rf"[A-Za-z0-9_-]{{1,{MAX_FUNCTION_NAME}}}")


def valid_function_name(name: object) -> bool:
    return isinstance(name, str) and _VALID.fullmatch(name) is not None


def builtin_function_name(tool_id: str, module: str, operation: str) -> str:
    name = f"{module}__{operation}"
    if valid_function_name(name):
        return name
    identity = json.dumps([tool_id, operation], ensure_ascii=False, separators=(",", ":"))
    checksum = hashlib.sha256(identity.encode()).hexdigest()[:12]
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:MAX_FUNCTION_NAME - 13]
    return f"{stem}_{checksum}"
