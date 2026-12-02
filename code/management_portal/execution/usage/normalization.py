"""Normalize token usage before projection or accounting."""
from typing import Any

from ..contracts import TOKEN_USAGE_KEYS, positive_int


def _first_usage_value(payload: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = positive_int(payload.get(key))
        if value:
            return value
    return 0


def normalize_token_usage(value: object) -> dict[str, int]:
    """Normalize one provider turn without retaining provider-specific payloads."""

    payload = value if isinstance(value, dict) else {}
    data = payload.get("last") if isinstance(payload.get("last"), dict) else payload
    input_details = next(
        (
            data.get(key)
            for key in ("input_tokens_details", "prompt_tokens_details")
            if isinstance(data.get(key), dict)
        ),
        {},
    )
    output_details = next(
        (
            data.get(key)
            for key in ("output_tokens_details", "completion_tokens_details")
            if isinstance(data.get(key), dict)
        ),
        {},
    )
    usage = {
        "input_tokens": _first_usage_value(
            data,
            "input_tokens",
            "inputTokens",
            "prompt_tokens",
            "promptTokens",
        ),
        "cached_input_tokens": _first_usage_value(
            data,
            "cached_input_tokens",
            "cachedInputTokens",
            "prompt_cache_hit_tokens",
        )
        or _first_usage_value(input_details, "cached_tokens", "cachedTokens"),
        "output_tokens": _first_usage_value(
            data,
            "output_tokens",
            "outputTokens",
            "completion_tokens",
            "completionTokens",
        ),
        "reasoning_output_tokens": _first_usage_value(
            data,
            "reasoning_output_tokens",
            "reasoningOutputTokens",
        )
        or _first_usage_value(
            output_details,
            "reasoning_tokens",
            "reasoningTokens",
            # Anthropic reports the thinking tokens inside the output count.
            "thinking_tokens",
        ),
        "total_tokens": _first_usage_value(
            data,
            "total_tokens",
            "totalTokens",
        ),
    }
    # Anthropic reports uncached input, cache writes and cache reads separately.
    # The canonical input count includes all three; only reads are cache hits.
    # Native fields are discarded below, keeping normalization idempotent.
    cache_read = _first_usage_value(data, "cache_read_input_tokens")
    cache_write = _first_usage_value(data, "cache_creation_input_tokens")
    usage["input_tokens"] += cache_read + cache_write
    if cache_read:
        usage["cached_input_tokens"] = cache_read
    if not usage["total_tokens"]:
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    return {key: usage[key] for key in TOKEN_USAGE_KEYS if usage[key] > 0}


def merge_normalized_usage(
    left: object,
    right: object,
) -> dict[str, int]:
    left_usage = normalize_token_usage(left)
    right_usage = normalize_token_usage(right)
    return {
        key: left_usage.get(key, 0) + right_usage.get(key, 0)
        for key in TOKEN_USAGE_KEYS
        if left_usage.get(key, 0) + right_usage.get(key, 0) > 0
    }


def remaining_normalized_usage(
    total: object,
    accounted: object,
) -> dict[str, int]:
    total_usage = normalize_token_usage(total)
    accounted_usage = normalize_token_usage(accounted)
    return {
        key: max(
            0,
            total_usage.get(key, 0) - accounted_usage.get(key, 0),
        )
        for key in TOKEN_USAGE_KEYS
        if total_usage.get(key, 0) > accounted_usage.get(key, 0)
    }
