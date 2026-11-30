"""Charts, period totals and rankings for one authorized Home token-usage variant."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from ...execution.usage.usage_read_model import bucket_groups, period_starts
from .agent_status_values import nonnegative_int


CHART_TOP_RESIDENT_LIMIT = 20


def _cap_token_map(values: dict[str, Any], limit: int) -> dict[str, int]:
    normalized = {
        str(key): nonnegative_int(value)
        for key, value in values.items()
        if str(key or "") and nonnegative_int(value)
    }
    raw_total = sum(normalized.values())
    limit = nonnegative_int(limit)
    if raw_total <= limit:
        return normalized
    if not limit:
        return {}

    scaled = {
        key: (value * limit) // raw_total
        for key, value in normalized.items()
    }
    remainder = limit - sum(scaled.values())
    ranked = sorted(
        normalized,
        key=lambda key: (normalized[key] * limit) % raw_total,
        reverse=True,
    )
    for key in ranked[:remainder]:
        scaled[key] += 1
    return {key: value for key, value in scaled.items() if value}


def _daily_usage_sources(resident: dict[str, Any], day: date) -> dict[str, Any]:
    """Execution tokens plus the native account gap (only the view with cache has one)."""
    key = day.isoformat()
    assigned = nonnegative_int((resident.get("daily_assigned") or {}).get(key))
    others = nonnegative_int((resident.get("daily_others") or {}).get(key))
    others += nonnegative_int((resident.get("daily_account_supplement") or {}).get(key))
    return {
        "total_tokens": assigned + others,
        "assigned_tokens": assigned,
        "other_tokens": others,
        "by_resident": {
            resident_id: nonnegative_int(tokens)
            for resident_id, tokens in ((resident.get("daily_by_resident") or {}).get(key) or {}).items()
        },
    }


def _resident_usage_ranking(resident: dict[str, Any], *, today: date) -> list[dict[str, Any]]:
    starts = period_starts(today)
    items: dict[str, dict[str, Any]] = {}
    for item in resident.get("residents") or []:
        resident_id = str(item.get("resident_id") or "")
        items[resident_id] = {**item, "periods": dict.fromkeys(starts, 0)}
    days = resident.get("daily_by_resident") or {}
    for key in sorted(days):
        day = date.fromisoformat(key)
        if not min(starts.values()) <= day <= today:
            continue
        for resident_id, tokens in _daily_usage_sources(resident, day)["by_resident"].items():
            if resident_id in items:
                for period, start in starts.items():
                    if day >= start:
                        items[resident_id]["periods"][period] += tokens
    return sorted(
        (item for item in items.values() if any(item["periods"].values())),
        key=lambda item: item["periods"]["year"], reverse=True,
    )


def _make_token_windows(resident: dict[str, Any], *, today: date) -> dict[str, Any]:
    starts = period_starts(today)
    out = {}
    for key, start in starts.items():
        totals = {
            "total_tokens": 0,
            "assigned_tokens": 0,
            "other_tokens": 0,
        }
        day = start
        while day <= today:
            merged = _daily_usage_sources(resident, day)
            for field in totals:
                totals[field] += merged[field]
            day += timedelta(days=1)
        out[key] = totals
    return out


def _resident_title_map(resident: dict[str, Any]) -> dict[str, str]:
    titles = {
        str(resident_id): str(title or resident_id)
        for resident_id, title in (resident.get("resident_titles") or {}).items()
        if str(resident_id or "")
    }
    titles.update({
        str(item.get("resident_id") or ""): str(item.get("title") or item.get("resident_id") or "")
        for item in resident.get("residents", [])
        if isinstance(item, dict)
        if str(item.get("resident_id") or "")
    })
    return titles


def _top_resident_keys(points: list[dict[str, Any]], limit: int = 3) -> list[str]:
    totals: dict[str, int] = {}
    for point in points:
        by_resident = point.get("by_resident") if isinstance(point.get("by_resident"), dict) else {}
        for resident_id, value in by_resident.items():
            totals[str(resident_id)] = totals.get(str(resident_id), 0) + nonnegative_int(value)
    return [key for key, _ in sorted(totals.items(), key=lambda item: item[1], reverse=True)[:limit]]


def _segment_point(point: dict[str, Any], top_keys: list[str], titles: dict[str, str]) -> dict[str, Any]:
    raw_by_resident = point.get("by_resident") if isinstance(point.get("by_resident"), dict) else {}
    total = nonnegative_int(point.get("tokens"))
    assigned_total = min(
        nonnegative_int(point.get("assigned_tokens", sum(
            nonnegative_int(value) for value in raw_by_resident.values()
        ))),
        total,
    )
    by_resident = _cap_token_map(raw_by_resident, assigned_total)
    segments = []
    assigned_top = 0
    for resident_id, value in by_resident.items():
        tokens = nonnegative_int(value)
        if resident_id in top_keys and tokens:
            assigned_top += tokens
            segments.append({
                "key": resident_id,
                "label": titles.get(resident_id) or resident_id,
                "tokens": tokens,
            })
    other_residents = assigned_total - assigned_top
    if other_residents:
        segments.append({"key": "other_residents", "label": "Other resident(s)", "tokens": other_residents})
    unregistered = total - assigned_total
    if unregistered:
        segments.append({"key": "unregistered", "label": "Unregistered session(s)", "tokens": unregistered})
    return {
        "date": str(point.get("date") or ""),
        "label": str(point.get("label") or point.get("date") or ""),
        "tokens": total,
        "assigned_tokens": assigned_total,
        "other_tokens": unregistered,
        "segments": segments,
    }


# Each grouping above a Resident: its Resident -> group membership and group titles.
USAGE_GROUPINGS = {
    "lineage": ("resident_lineages", "lineage_titles"),
    "project": ("resident_projects", "project_titles"),
}


def _group_token_map(tokens: dict[str, int], resident: dict[str, Any], group_by: str) -> dict[str, int]:
    membership_key, titles_key = USAGE_GROUPINGS[group_by]
    membership = resident.get(membership_key) or {}
    titles = resident.get(titles_key) or {}
    grouped: dict[str, int] = {}
    for resident_id, value in tokens.items():
        group_id = membership.get(resident_id)
        if group_id and group_id in titles:
            grouped[group_id] = grouped.get(group_id, 0) + nonnegative_int(value)
    return grouped


def _group_usage_ranking(residents: list[dict[str, Any]], resident: dict[str, Any], group_by: str) -> list[dict[str, Any]]:
    titles = resident.get(USAGE_GROUPINGS[group_by][1]) or {}
    groups: dict[str, dict[str, Any]] = {}
    for period in ("today", "week", "month", "year"):
        tokens = {item["resident_id"]: item["periods"].get(period, 0) for item in residents}
        for group_id, value in _group_token_map(tokens, resident, group_by).items():
            item = groups.setdefault(group_id, {
                f"{group_by}_id": group_id,
                "title": titles[group_id],
                "periods": {},
            })
            item["periods"][period] = value
    return list(groups.values())


def _build_chart_series(resident: dict[str, Any], *, today: date, group_by: str = "resident") -> dict[str, list[dict[str, Any]]]:
    titles = _resident_title_map(resident)

    def daily_points(start: date) -> list[dict[str, Any]]:
        days = max(1, (today - start).days + 1)
        points = []
        for offset in range(days):
            day = start + timedelta(days=offset)
            key = day.isoformat()
            merged = _daily_usage_sources(resident, day)
            points.append({
                "date": key,
                "label": key,
                "tokens": merged["total_tokens"],
                "assigned_tokens": merged["assigned_tokens"],
                "unregistered_tokens": merged["other_tokens"],
                "by_resident": merged["by_resident"],
            })
        return points

    def monthly_points(start: date) -> list[dict[str, Any]]:
        months: dict[str, dict[str, Any]] = {}
        for point in daily_points(start):
            month_key = str(point.get("date") or "")[:7]
            month = months.setdefault(month_key, {
                "date": month_key,
                "label": month_key,
                "tokens": 0,
                "assigned_tokens": 0,
                "unregistered_tokens": 0,
                "by_resident": {},
            })
            month["tokens"] += nonnegative_int(point.get("tokens"))
            month["assigned_tokens"] += nonnegative_int(point.get("assigned_tokens"))
            month["unregistered_tokens"] += nonnegative_int(
                point.get("unregistered_tokens")
            )
            for resident_id, value in (point.get("by_resident") or {}).items():
                month["by_resident"][resident_id] = (
                    month["by_resident"].get(resident_id, 0)
                    + nonnegative_int(value)
                )
        return list(months.values())

    hourly_points = []
    for hour in range(24):
        key = f"{hour:02d}:00"
        by_resident = (resident.get("hourly_today_by_resident") or {}).get(key) or {}
        assigned = max(
            sum(nonnegative_int(value) for value in by_resident.values()),
            nonnegative_int((resident.get("hourly_today_assigned") or {}).get(key)),
        )
        tracked_other = nonnegative_int((resident.get("hourly_today_others") or {}).get(key))
        hourly_points.append({
            "date": f"{today.isoformat()} {key}",
            "label": key,
            "tokens": assigned + tracked_other,
            "assigned_tokens": assigned,
            "unregistered_tokens": tracked_other,
            "by_resident": by_resident,
        })

    starts = period_starts(today)
    raw = {
        "today": hourly_points,
        "week": daily_points(starts["week"]),
        "month": daily_points(starts["month"]),
        "year": monthly_points(starts["year"]),
    }
    out: dict[str, list[dict[str, Any]]] = {}
    if group_by in USAGE_GROUPINGS:
        titles = resident.get(USAGE_GROUPINGS[group_by][1]) or {}
    for key, points in raw.items():
        if group_by in USAGE_GROUPINGS:
            points = [{
                **point,
                "by_resident": _group_token_map(point["by_resident"], resident, group_by),
            } for point in points]
        top_keys = _top_resident_keys(points, limit=CHART_TOP_RESIDENT_LIMIT)
        out[key] = [_segment_point(point, top_keys, titles) for point in points]
    return out


def _complete_today_bucket_groups(resident: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Reuse the authorized hourly projection before chart top-N truncation."""
    start_value = resident.get("today_start")
    if not start_value:
        # No observed scope means no evidence, rather than a fabricated zero day.
        return {"resident": [], **{group_by: [] for group_by in USAGE_GROUPINGS}}
    start = datetime.fromisoformat(start_value)
    buckets = {"resident": {}, **{group_by: {} for group_by in USAGE_GROUPINGS}}
    for hour in range(24):
        key = f"{hour:02d}:00"
        bucket = (start + timedelta(hours=hour)).isoformat(timespec="seconds")
        visible = (resident.get("hourly_today_by_resident") or {}).get(key) or {}
        total = (nonnegative_int((resident.get("hourly_today_assigned") or {}).get(key))
                 + nonnegative_int((resident.get("hourly_today_others") or {}).get(key)))
        named_by_kind = {"resident": visible, **{group_by: _group_token_map(visible, resident, group_by)
                                                 for group_by in USAGE_GROUPINGS}}
        for kind, named in named_by_kind.items():
            groups = {rid: nonnegative_int(value) for rid, value in named.items()}
            anonymous = total - sum(groups.values())
            if anonymous:
                groups[""] = anonymous
            buckets[kind][bucket] = groups
    return {kind: bucket_groups(values) for kind, values in buckets.items()}


def build_payload(
    resident: dict[str, Any],
    *,
    today: date,
    include_cached_input: bool,
) -> dict[str, Any]:
    windows = _make_token_windows(resident, today=today)
    residents = _resident_usage_ranking(resident, today=today)
    return {
        "windows": windows,
        "chart_series": _build_chart_series(resident, today=today),
        "lineage_chart_series": _build_chart_series(resident, today=today, group_by="lineage"),
        "project_chart_series": _build_chart_series(resident, today=today, group_by="project"),
        "bucket_groups": _complete_today_bucket_groups(resident),
        "residents": residents,
        "lineages": _group_usage_ranking(residents, resident, "lineage"),
        "projects": _group_usage_ranking(residents, resident, "project"),
        "status": str(resident.get("status") or "ok"),
        "error": str(resident.get("error") or ""),
        "refreshing": bool(resident.get("refreshing")),
        "updated_at": str(resident.get("updated_at") or ""),
        "include_cached_input": include_cached_input,
        "source": "execution_ledger_and_account_daily",
        "providers": resident.get("providers") or [],
    }
