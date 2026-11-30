from __future__ import annotations

import copy
import threading
import time
from typing import Any


_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_refreshes: dict[str, threading.Event] = {}


def runtime_catalog(client: Any, account_id: str) -> dict[str, Any]:
    while True:
        with _lock:
            cached = _cache.get(account_id)
            if cached and time.monotonic() - cached[0] < 60:
                refresh = None
                break
            refresh = _refreshes.get(account_id)
            if refresh is None:
                refresh = _refreshes[account_id] = threading.Event()
                break
        refresh.wait()

    if refresh is None:
        return copy.deepcopy(cached[1])
    try:
        value = _read_catalog(client, account_id)
        with _lock:
            _cache[account_id] = (time.monotonic(), value)
    finally:
        with _lock:
            _refreshes.pop(account_id).set()
    return copy.deepcopy(value)


def _read_catalog(client: Any, account_id: str) -> dict[str, Any]:
    models = []
    cursor = None
    for _ in range(20):
        result = client.request("model/list", {"limit": 100, "cursor": cursor}, timeout=30)
        models.extend(model for model in result.get("data", []) if not model.get("hidden"))
        next_cursor = result.get("nextCursor")
        if not next_cursor:
            break
        if next_cursor == cursor:
            raise ValueError("Provider model catalog repeated a cursor")
        cursor = next_cursor
    else:
        raise ValueError("Provider model catalog exceeds the page limit")
    if not models:
        raise ValueError("Provider returned no available models")
    defaults = next((model for model in models if model.get("isDefault")), models[0])
    return {
        "source": "model/list", "account_id": account_id,
        "models": [model["model"] for model in models],
        "default_model": defaults["model"], "default_reasoning_effort": defaults.get("defaultReasoningEffort", ""),
        "efforts_by_model": {model["model"]: [option["reasoningEffort"] for option in model.get("supportedReasoningEfforts", [])] for model in models},
        "default_efforts_by_model": {model["model"]: model.get("defaultReasoningEffort", "") for model in models},
        "service_tiers_by_model": {model["model"]: model.get("serviceTiers", []) for model in models},
        "input_modalities_by_model": {model["model"]: model.get("inputModalities", []) for model in models},
    }
