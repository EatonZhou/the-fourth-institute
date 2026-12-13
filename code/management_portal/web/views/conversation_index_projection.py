from __future__ import annotations

from management_common.state.reads import notification_key
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlencode

from management_common.terminal_status import canonical_status_spelling
from management_portal.web.views.conversation_completion import completion_signature
from management_portal.society_service import get_society_service
from management_portal.society_service.resident.avatar import get_avatars, projection_fields
from management_portal.web.http_timing import timed_call


def _same_actor(left: object, right: object) -> bool:
    left_id = str(left or "").strip()
    return bool(left_id) and left_id.casefold() == str(right or "").strip().casefold()


def activity_timestamp(value: object) -> float:
    """Normalize activity times for both projection and index ordering."""
    if isinstance(value, (int, float)):
        numeric = float(value)
        return numeric / 1000 if numeric > 10_000_000_000 else numeric
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        numeric = float(text)
    except ValueError:
        numeric = 0.0
    if numeric:
        return numeric / 1000 if numeric > 10_000_000_000 else numeric
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _iso_time(value: object) -> str:
    # Keep the source's precision: Residents are paged by exact activity times,
    # and a list showing them rounded could order a page boundary differently.
    try:
        parsed = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
    except ValueError:
        parsed = None
    if parsed is not None and parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    timestamp = activity_timestamp(value)
    if not timestamp:
        return str(value or "").strip()
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")


def _latest_time(*values: object) -> str:
    return _iso_time(max(values, key=activity_timestamp, default=""))


def _completion_payload(
    actor: str,
    *,
    completion_id: object = "",
    input_message_id: object = "",
    completed_at: object = "",
) -> dict[str, Any]:
    clean_completion_id = str(completion_id or "").strip()
    if not clean_completion_id:
        return {}
    return {
        "schema_version": 1,
        "request_actor": str(actor or "").strip(),
        "completion_id": clean_completion_id,
        "input_message_id": str(input_message_id or "").strip(),
        "completed_at": _iso_time(completed_at),
    }


def _completion_from_public(value: object, actor: str) -> dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    request_actor = str(source.get("request_actor") or "").strip()
    if not request_actor or not _same_actor(request_actor, actor):
        return {}
    return _completion_payload(
        request_actor,
        completion_id=source.get("completion_id"),
        input_message_id=source.get("input_message_id"),
        completed_at=source.get("completed_at"),
    )


def _resident_status(snapshot: object) -> str:
    source_snapshot = snapshot if isinstance(snapshot, dict) else {}
    state = source_snapshot.get("state")
    source = state if isinstance(state, dict) else {}
    status = str(source.get("work_state") or "idle").strip().lower()
    if status == "finalization_failed":
        return status
    family_state = (source.get("family_activity") or {}).get("work_state")
    if family_state in {"idle", "queued", "running"}:
        return family_state
    if status in {"running", "stopping"}:
        return "running"
    if status == "queued":
        return "queued"
    latest_input = source_snapshot.get("latest_input_state")
    terminal_status = str(
        latest_input.get("state") if isinstance(latest_input, dict) else ""
    ).strip().lower()
    if terminal_status == "failed":
        return "failed"
    if canonical_status_spelling(terminal_status) in {"cancelled", "interrupted"}:
        return "interrupted"
    return "idle"


def resident_state_snapshots(
    actor: str,
    resident_ids: list[str],
) -> dict[str, dict[str, Any]]:
    if not resident_ids:
        return {}
    payload = timed_call("portal_conv_states", get_society_service().resident.get_resident_list_states,
        resident_ids,
        actor,
    )
    return {
        str(item.get("resident_id") or ""): item
        for item in (
            payload.get("items") if isinstance(payload, dict) else []
        ) or []
        if isinstance(item, dict)
    }


def _entry(
    *,
    key: str,
    title: object,
    subtitle: object,
    surface: str,
    surface_label: str,
    kind: str,
    url: str,
    updated_at: object,
    status: str = "idle",
    completion: object = None,
    resident_id: object = "",
    cursor: object = 0,
    intake_state: object = "",
    account_id: object = "",
) -> dict[str, Any]:
    entry = {
        "key": str(key),
        "title": str(title or "Agent conversation").strip()[:240],
        "subtitle": str(subtitle or "").strip()[:320],
        "surface": str(surface),
        "surface_label": str(surface_label),
        "kind": str(kind),
        "url": str(url),
        "updated_at": _iso_time(updated_at),
        "status": (
            status
            if status in {
                "idle", "queued", "running", "failed", "interrupted", "archived"
            }
            else "idle"
        ),
        "completion_signature": completion_signature(completion),
    }
    if str(resident_id or "").strip():
        entry["resident_id"] = str(resident_id).strip()
        entry["account_id"] = str(account_id or "").strip()
        entry["cursor"] = max(0, int(cursor or 0))
        normalized_intake = str(intake_state or "").strip().lower()
        if normalized_intake in {"open", "closed"}:
            entry["intake_state"] = normalized_intake
    return entry


def _lineage_url(
    lineage_id: object,
    resident_id: object,
) -> str:
    params = [
        ("lineage", str(lineage_id or "")),
        ("resident", str(resident_id or "")),
    ]
    return f"/lineage?{urlencode(params)}"


def _resident_session_url(resident_id: str, lineage_id: str | None = None) -> str:
    lineage_id = str(lineage_id or "").strip()
    return _lineage_url(lineage_id, resident_id) if lineage_id else f"/lineage?resident={quote(resident_id)}"


def resident_navigation_urls(resident_ids: list[str], actor: str) -> dict[str, str | None]:
    routes = get_society_service().resident.resolve_resident_identities(resident_ids, actor)
    return {key: _resident_session_url(key, lineage) if lineage is not None else None
            for key, lineage in routes.items()}


def get_resident_navigation(
    resident_id: str,
    *,
    actor: str,
) -> dict[str, Any]:
    actor_id = str(actor or "").strip()
    exact_resident_id = str(resident_id or "").strip()
    identity = get_society_service().resident.resolve_resident_identity(
        exact_resident_id,
        actor_id,
    )
    url = _resident_session_url(exact_resident_id, identity.get("lineage_id"))
    return {
        "resident_id": exact_resident_id,
        "url": url,
    }


def resident_pin_entries(actor: str, resident_ids: list[str]) -> list[dict[str, Any]]:
    """Only visible identities can produce a pre-conversation pin."""
    if not resident_ids:
        return []
    residents = get_society_service().resident.list_resident_mailbox_identities(resident_ids, actor)
    snapshots = resident_state_snapshots(actor, [item["resident_id"] for item in residents])
    entries = []
    for item in residents:
        rid = item["resident_id"]
        if rid not in snapshots:
            continue
        entries.append(_resident_entry(item, snapshots[rid], item.get("lineage_id"),
                                       updated_at=item.get("updated_at") or item.get("created_at")))
    _attach_resident_avatars(entries)
    return entries


def lineage_human_notification_entries(
    actor: str,
    lineage_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    if lineage_ids is not None and not lineage_ids:
        return []
    actor_id = str(actor or "").strip()
    payload = timed_call("portal_conv_notifications", get_society_service().lineage.list_lineage_human_notifications,
        actor_id,
        sorted(lineage_ids) if lineage_ids is not None else None,
    )
    definitions = payload.get("lineages") if isinstance(payload, dict) else []
    entries: list[dict[str, Any]] = []
    for lineage in definitions:
        lineage_id = str(lineage.get("lineage_id") or "").strip()
        notifications = lineage.get("notifications") or []
        for notification in notifications:
            notification_id = str(notification.get("id") or "").strip()
            if not notification_id:
                continue
            completed_at = notification["created_at"]
            summary = notification["message"]
            entry = _entry(
                key=notification_key(lineage_id, notification_id),
                title=notification.get("title") or "通知",
                subtitle=summary or "Human notification",
                surface="lineage" if lineage_id else "portal",
                surface_label="Lineage" if lineage_id else "Portal",
                kind="lineage-notification",
                url=f"/lineage?{urlencode({'lineage': lineage_id})}" if lineage_id else "/",
                updated_at=completed_at,
            )
            # Notification details are a recipient-authorized fact, separate
            # from the bounded list preview. Conversation bodies stay absent.
            entry["notification"] = {
                "id": notification_id,
                "message": str(notification.get("message") or ""),
                "severity": str(notification.get("severity") or "info"),
                "created_by": str(notification.get("created_by") or ""),
                "created_at": str(notification.get("created_at") or completed_at),
                "lineage_id": lineage_id,
                "lineage_title": str(lineage.get("title") or ""),
                "trigger_path_id": str(notification.get("trigger_path_id") or ""),
            }
            entries.append(entry)
    return entries


def has_mailbox_activity(resident: dict[str, Any]) -> bool:
    """The viewer spoke here or received a message here."""
    return bool(activity_timestamp(resident.get("actor_last_user_message_at"))
                or activity_timestamp(resident.get("actor_addressed_at")))


def _attach_resident_avatars(entries: list[dict[str, Any]]) -> None:
    """Read existing bindings together, allocating only for actual Mailbox rows."""
    if not entries:
        return
    avatars = get_avatars(entry["resident_id"] for entry in entries)
    fields = {rid: projection_fields(avatar) for rid, avatar in avatars.items()}
    for entry in entries:
        entry.update(fields[entry["resident_id"]])


def _resident_entry(item, snapshot, lineage_id, *, updated_at, completion=None, parent=None):
    rid = str(item["resident_id"]).strip()
    if parent is None:
        title = item.get("title") or rid
        subtitle = item.get("lineage_title") or item.get("lineage_id") or "Resident"
    else:
        parent_title = parent.get("title") or parent["resident_id"]
        title = item.get("label") or f"{parent_title} derived Resident"
        subtitle = item.get("lineage_title") or parent.get("lineage_title") or parent_title
    return _entry(
        key=f"resident:{rid}", title=title, subtitle=subtitle,
        surface="lineage", surface_label="Lineage",
        kind="resident-main" if parent is None else "resident",
        url=_resident_session_url(rid, lineage_id),
        updated_at=updated_at, status=_resident_status(snapshot), completion=completion,
        resident_id=rid, account_id=item.get("account_id"), cursor=snapshot.get("cursor"),
        intake_state=(snapshot.get("state") or {}).get("intake_state", "open"),
    )


def resident_entries(
    actor: str,
    resident_payload: object,
    lineage_sessions: dict[str, str] | None = None,
    *,
    known_states: dict | None = None,
) -> list[dict[str, Any]]:
    payload = resident_payload if isinstance(resident_payload, dict) else {}
    residents = [item for item in payload.get("residents") or []
                 if isinstance(item, dict) and str(item.get("resident_id") or "").strip()]
    roots = {str(item["resident_id"]).strip() for item in residents}
    # Preserve all candidate rows until normalized_entries resolves ties, but
    # hydrate each visible Resident only once. A root always wins over a preview.
    rows = []
    for item in residents:
        if has_mailbox_activity(item):
            rows.append((item, None))
        for child in item.get("family_residents_preview") or []:
            if not isinstance(child, dict):
                continue
            rid = str(child.get("resident_id") or "").strip()
            if rid and rid not in roots and activity_timestamp(child.get("actor_last_user_message_at")):
                rows.append((child, item))

    snapshots = dict(known_states or {})
    missing = dict.fromkeys(str(item["resident_id"]).strip() for item, _ in rows)
    if ids := [rid for rid in missing if rid not in snapshots]:
        snapshots.update(resident_state_snapshots(actor, ids))
    entries = []
    for item, parent in rows:
        rid = str(item["resident_id"]).strip()
        completion = _completion_from_public(item.get("unread_signature"), actor)
        last = "last_interaction_at" if parent is not None else "last_token_usage_at"
        updated = item.get("activity_at") if parent is None else None
        entries.append(_resident_entry(
            item, snapshots.get(rid) or {}, (lineage_sessions or {}).get(rid),
            updated_at=updated or _latest_time(
                completion.get("completed_at"), item.get("actor_last_user_message_at"),
                item.get(last) if _same_actor(item.get("last_user_actor"), actor) else "",
            ),
            completion=completion, parent=parent,
        ))
    _attach_resident_avatars(entries)
    return entries


def collect_entries(
    *,
    actor: str,
    resident_payload: object = None,
    resident_ids: list[str] | None = None,
    lineage_ids: list[str] | None = None,
    known_states: dict | None = None,
) -> list[dict[str, Any]]:
    resident_filter = (
        {str(item).strip() for item in resident_ids if str(item).strip()}
        if resident_ids is not None
        else None
    )
    lineage_filter = (
        {str(item).strip() for item in lineage_ids if str(item).strip()}
        if lineage_ids is not None
        else None
    )
    if resident_payload is None:
        resident_payload = get_society_service().resident.list_resident_conversation_activity(
            actor,
            sorted(resident_filter) if resident_filter is not None else None,
        )
    routes = {
        str(item.get("resident_id") or ""): str(item.get("lineage_id") or "")
        for item in (
            resident_payload.get("residents")
            if isinstance(resident_payload, dict)
            else []
        ) or []
        if isinstance(item, dict)
    }
    return [
        *lineage_human_notification_entries(actor, lineage_filter),
        *resident_entries(actor, resident_payload, routes, known_states=known_states),
    ]
