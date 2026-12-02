"""Row values and identifiers shared by AgentData records."""
from __future__ import annotations

from management_common.canonical_json import canonical_json as canonical_json
import json
import secrets
from collections.abc import Iterable, Sequence
from typing import Any

from ..agent_data_contract import (
    chat_segment_id as chat_segment_id, finish_conversation_summary as finish_conversation_summary,
    stable_segment_id as stable_segment_id,
)
from management_common.clock import utc_now_iso_millis as utc_now
from management_common.json_columns import json_text


def json_document(value: object) -> str:
    """``canonical_json`` text for a JSON column (see json_columns)."""
    return json_text(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def new_identifier(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def clean_string_tuple(value: object) -> tuple[str, ...]:
    raw: object = value
    if isinstance(value, str):
        try:
            raw = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            raw = ()
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return ()
    return tuple(sorted({
        str(item or "").strip()
        for item in raw
        if str(item or "").strip()
    }))


FIELD_NOT_PROVIDED = object()


def in_batches(values: Sequence[Any], size: int = 500) -> Iterable[Sequence[Any]]:
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]
