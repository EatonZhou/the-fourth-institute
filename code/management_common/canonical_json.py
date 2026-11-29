"""Sorted JSON text and its UTF-8 digest for versioned Portal contracts."""
import hashlib
import json


def canonical_json(value, *, ensure_ascii=False, compact=True, allow_nan=True, default=None) -> str:
    """Serialize sorted keys with the escaping and spacing of the caller's wire format."""
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=ensure_ascii,
        separators=(",", ":") if compact else None,
        allow_nan=allow_nan,
        default=default,
    )


def canonical_json_digest(value, **options) -> str:
    """SHA-256 over the UTF-8 serialization without a final newline."""
    return hashlib.sha256(canonical_json(value, **options).encode("utf-8")).hexdigest()
