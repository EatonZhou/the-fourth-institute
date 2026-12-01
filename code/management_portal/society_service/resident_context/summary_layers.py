"""Temporal memory with a shared budget and per-input consolidation."""
from __future__ import annotations

from .evidence import SUMMARY_FIELDS, character_count, check_budget, policy, utc_now, validate_summary


def project(layers: dict, resolved_threads=()) -> dict:
    result = {}
    for key in SUMMARY_FIELDS:
        values = []
        for layer in ("recent", "phase", "long_term"):
            value = layers.get(layer, {}).get(key)
            values.extend(value if isinstance(value, list) else ([value] if value else []))
        values = list(dict.fromkeys(values))
        if key == "active_threads":
            values = [value for value in values if value not in resolved_threads]
        # String fields are a current view; the older descriptions remain in
        # the temporal maintenance view, without creating another summary.
        result[key] = (values[0] if values else "") if key in {"current_focus", "branch_delta"} else values
    # Global-summary evidence carries current unfinished requests alongside
    # the nine semantic fields. Keep that observation only from recent.
    recent = layers.get("recent", {})
    if "pending_requests" in recent:
        result["pending_requests"] = [dict(item) for item in recent["pending_requests"]]
    return result


def initial(summary: dict, updated_at: str = "") -> tuple[dict, dict]:
    timestamp = updated_at or utc_now()
    return ({"recent": summary, "phase": {}, "long_term": {}},
            {"phase_at": timestamp, "long_term_at": timestamp, "pending_rounds": {"phase": [], "long_term": []}})


def pending_rounds(state: dict) -> dict:
    pending = state.get("pending_rounds")
    if (not isinstance(pending, dict) or set(pending) != {"phase", "long_term"}
            or any(not isinstance(ids, list) or any(not isinstance(mid, str) or not mid for mid in ids)
                   or len(ids) != len(set(ids)) for ids in pending.values())):
        raise ValueError("Summary consolidation inputs require owner maintenance")
    return {level: list(ids) for level, ids in pending.items()}


def with_pending_rounds(state: dict, pending: dict) -> dict:
    # Counts are projections; only the input identities are persisted.
    return {**{key: value for key, value in state.items()
               if key not in {"phase_rounds", "long_term_rounds"}}, "pending_rounds": pending}


def counters(state: dict) -> dict:
    return {f"{level}_rounds": len(ids) for level, ids in pending_rounds(state).items()}


def due(layers: dict, state: dict) -> dict:
    # Only new covered work or capacity makes a layer due. Elapsed time alone
    # never does: an idle member has nothing new to condense.
    limits = policy()
    # Maintenance views expose counts, while stored state carries input IDs.
    # The store validates the canonical persisted state before reaching here.
    counts = counters(state) if "pending_rounds" in state else {key: state[key] for key in ("phase_rounds", "long_term_rounds")}
    has_recent = bool(character_count(layers.get("recent", {})))
    has_phase = bool(character_count(layers.get("phase", {})))
    long_due = (has_recent or has_phase) and counts["long_term_rounds"] >= limits["long_term_rounds"]
    phase_due = has_recent and counts["phase_rounds"] >= limits["phase_rounds"]
    total = character_count(layers)
    pressure = not state.get("budget_reviewed") and total >= limits["total_chars"] * .8
    return {"due": bool(long_due or phase_due or pressure),
            "level": "long_term" if long_due else "phase",
            "reason": "budget" if pressure else "rounds" if long_due or phase_due else "",
            "total_chars": total, "policy": limits}


def consolidate(layers: dict, state: dict, request: dict) -> tuple[dict, dict]:
    if not isinstance(request, dict) or set(request) - {"phase", "long_term", "resolved_threads", "consolidated_message_ids"}:
        raise ValueError("consolidation 只接受 phase、long_term、resolved_threads、consolidated_message_ids")
    if "phase" not in request:
        raise ValueError("consolidation 必须给出 phase；长期归纳可同时替换 long_term")
    ids = request.get("consolidated_message_ids")
    if not isinstance(ids, list) or any(not isinstance(mid, str) or not mid for mid in ids):
        raise ValueError("consolidated_message_ids 必须是有效输入 ID 的数组")
    submitted = set(ids)
    pending = pending_rounds(state)
    long_rounds = len(submitted.intersection(pending["long_term"]))
    if long_rounds >= policy()["long_term_rounds"] and "long_term" not in request:
        raise ValueError("已达到长期归纳条件，请同时提交 long_term")
    levels = [level for level in ("phase", "long_term") if level in request]
    clean = {**layers, **{level: validate_summary(request[level]) if request[level] else {} for level in levels}}
    resolved = request.get("resolved_threads", {})
    if not isinstance(resolved, dict) or any(not isinstance(v, str) or not v.strip() for v in resolved.values()):
        raise ValueError("resolved_threads 是原未决事项到解决、取消或交接说明的映射")
    closed = set(state.get("resolved_threads", []))
    old_threads = project(layers, closed)["active_threads"]
    if set(resolved) - (set(old_threads) | closed):
        raise ValueError("resolved_threads 只能关闭已有未决事项")
    closed.update(resolved)
    for level in levels:
        layer = clean[level]
        if layer:
            layer["active_threads"] = [item for item in layer.get("active_threads", []) if item not in closed]
    retained = project(clean, closed)["active_threads"]
    missing = [item for item in old_threads if item not in closed and item not in retained]
    if missing:
        clean["phase"].setdefault("active_threads", []).extend(missing)
    if not character_count(clean):
        raise ValueError("归纳结果不能为空")
    check_budget(clean, retained_chars=sum(character_count(layer) for key, layer in clean.items() if key not in levels))
    state = {**state, "resolved_threads": sorted(closed)}
    remaining = {**pending}
    for level in levels:
        remaining[level] = [mid for mid in pending[level] if mid not in submitted]
        if remaining[level] != pending[level]:
            state[f"{level}_at"] = utc_now()
    if not remaining["phase"]:
        state["budget_reviewed"] = True
    state = with_pending_rounds(state, remaining)
    return clean, state
