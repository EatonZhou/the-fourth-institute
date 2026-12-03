from __future__ import annotations

from management_common.canonical_json import canonical_json_digest
from typing import Any

from management_portal.society_service import get_society_service
from management_portal.web.views import conversation_index_projection
from management_portal.society_service.conversation import read_state as conversation_read_state
from management_portal.web.views import mailbox_sources
from management_portal.web.views.conversation_completion import marker_order
from management_portal.web.http_timing import timed_call


SCHEMA = "tfi.portal.agent-conversation-index.v1"


def section_of(entry: dict[str, Any], *, conversation_prefixes: tuple[str, ...] | None = None) -> str:
    """The index owns whether opening an item leads to a replyable Chat."""
    if entry.get("kind") in {"resident-main", "resident"}:
        return "conversation"
    if conversation_prefixes is None:
        conversation_prefixes = mailbox_sources.conversation_prefixes()
    return "conversation" if str(entry.get("key") or "").startswith(conversation_prefixes) else "notification"


def section_of_key(key: str) -> str:
    return "conversation" if str(key).startswith(("resident:", *mailbox_sources.conversation_prefixes())) else "notification"


def summarize_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    sections = {section: {"count": 0, "unread_count": 0} for section in ("conversation", "notification")}
    prefixes = mailbox_sources.conversation_prefixes()
    for entry in entries:
        section = sections[section_of(entry, conversation_prefixes=prefixes)]
        section["count"] += 1
        section["unread_count"] += bool(entry.get("attention_unread", entry.get("unread")))
    return {"unread_count": sum(section["unread_count"] for section in sections.values()), "sections": sections}


def canonical_resident_cursor(actor: str, resident_id: str) -> int:
    """Read the event cursor from the canonical Resident state owner."""

    snapshot = get_society_service().resident.get_resident_state(
        str(resident_id or "").strip(),
        str(actor or "").strip(),
    )
    return max(0, int(snapshot.get("cursor") or 0))


def normalized_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized_by_key: dict[str, dict[str, Any]] = {}
    prefixes = mailbox_sources.conversation_prefixes()
    for raw_entry in entries:
        key = str(raw_entry.get("key") or "")
        if not key:
            continue
        entry = dict(raw_entry)
        entry["section"] = section_of(entry, conversation_prefixes=prefixes)
        # The time stays the one the list was paged by; it already counts the completion.
        if entry.get("completion_signature") and not marker_order(entry["completion_signature"])[2]:
            entry["completion_signature"] = ""
        current = normalized_by_key.get(key)
        if current is None or (
            max(0, int(entry.get("cursor") or 0)),
            conversation_index_projection.activity_timestamp(entry.get("updated_at")),
        ) >= (
            max(0, int(current.get("cursor") or 0)),
            conversation_index_projection.activity_timestamp(current.get("updated_at")),
        ):
            normalized_by_key[key] = entry
    return newest_first(list(normalized_by_key.values()))


def newest_first(entries: list[dict[str, Any]], *, pinned_first: bool = False) -> list[dict[str, Any]]:
    """Newest activity first; equal times by key ascending, as the activity pages order them."""
    entries.sort(key=lambda item: str(item.get("key") or ""))
    entries.sort(key=lambda item: (
        bool(item.get("pinned")) if pinned_first else False, conversation_index_projection.activity_timestamp(item.get("updated_at")),
    ), reverse=True)
    return entries


def build_entries(
    actor: str,
    *,
    resident_payload: object = None,
    resident_ids: list[str] | None = None,
    review_items: object = None,
) -> list[dict[str, Any]]:
    del review_items
    actor_id = str(actor or "").strip()
    if not actor_id:
        return []
    entries = conversation_index_projection.collect_entries(
        actor=actor_id,
        resident_payload=resident_payload,
        resident_ids=resident_ids,
        lineage_ids=[] if resident_ids is not None else None,
    )
    # A user can pin a node from its Menu before talking to it. Pins are viewer
    # state, not synthetic messages or read receipts in the conversation owner.
    present = {item.get("key") for item in entries}
    requested = set(resident_ids) if resident_ids is not None else None
    for key in conversation_read_state.load(actor_id).get("pinned_keys") or []:
        if not key.startswith("resident:") or key in present:
            continue
        resident_id = key.removeprefix("resident:")
        if requested is not None and resident_id not in requested:
            continue
        try:
            entries.append(conversation_index_projection.resident_pin_entry(actor_id, resident_id))
        except (KeyError, PermissionError):
            # Confirmed deletion or lost access releases the pin on the head read.
            continue
    return normalized_entries(
        [dict(item) for item in entries or [] if isinstance(item, dict)]
    )


def build_entries_page(
    actor: str, *, page_size: int = 50, page_token: str = "",
) -> dict[str, Any]:
    resident_payload = timed_call("portal_conv_activity",
        conversation_index_projection.get_society_service().resident.list_resident_conversation_activity,
        actor, page_size=page_size, page_token=page_token,
    )
    entries = conversation_index_projection.collect_entries(
        actor=actor,
        resident_payload=resident_payload,
        lineage_ids=[] if page_token else None,
    )
    return {
        "entries": normalized_entries(entries),
        "next_page_token": str(resident_payload.get("next_page_token") or ""),
        "page_size": page_size,
        "paged": True,
    }


def unread_resident_entries(actor: str, read_state: dict[str, Any], *, known_keys: set[str] | None = None) -> list[dict[str, Any]]:
    """The viewer's unread Resident rows; activity pages and transcripts are not unread state."""
    candidates = {
        key.removeprefix("resident:"): conversation_read_state.row(read_state, key)
        for key in conversation_read_state.unread_keys(read_state) if key.startswith("resident:") and not (known_keys and key in known_keys)
    }
    if not candidates:
        return []
    # A read receipt can outlive the conversation. Use the same authorized
    # activity projection as a list row, without loading state or controls.
    records = get_society_service().resident.list_resident_conversation_activity(actor, list(candidates))["residents"]
    eligible = []
    for record in records:
        resident_id = record["resident_id"]
        if not conversation_index_projection.has_mailbox_activity(record):
            continue
        row = candidates[resident_id]
        if row.get("dismissed_through") and not row.get("pinned") and (
            conversation_index_projection.activity_timestamp(record.get("activity_at"))
            <= conversation_index_projection.activity_timestamp(row["dismissed_through"])
        ):
            continue
        eligible.append(resident_id)
    return [{
        "key": "resident:" + resident_id, "resident_id": resident_id,
        "kind": "resident-main", "section": "conversation", "unread": True,
        "read_revision": candidates[resident_id]["read_revision"],
        "muted": bool(candidates[resident_id].get("muted")),
        "attention_unread": not candidates[resident_id].get("muted", False),
    } for resident_id in eligible]


def mailbox_summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """One compact membership projection from which all badge totals derive."""
    fields = ("key", "kind", "section", "resident_id", "read_revision",
              "unread", "attention_unread", "muted", "unread_mention_count", "pinned", "cursor")
    return {
        **summarize_entries(entries),
        "entries": [{key: item[key] for key in fields if key in item} for item in entries
                    if item.get("attention_unread", item.get("unread"))],
    }


def decorate_entries(
    entries: list[dict[str, Any]],
    read_state: object,
) -> dict[str, Any]:
    public_entries: list[dict[str, Any]] = []
    prefixes = mailbox_sources.conversation_prefixes()
    own_read_state = mailbox_sources.own_read_state_prefixes()
    for raw in entries:
        entry = dict(raw)
        row = conversation_read_state.row(read_state, str(entry.get("key") or ""))
        entry["section"] = section_of(entry, conversation_prefixes=prefixes)
        entry["pinned"] = entry["section"] == "conversation" and row["pinned"]
        # "清除全部" hides a conversation until its activity passes the clear.
        if not entry["pinned"] and row["dismissed_through"] and (
            conversation_index_projection.activity_timestamp(entry.get("updated_at")) <= conversation_index_projection.activity_timestamp(row["dismissed_through"])
        ):
            continue
        # An item whose feature keeps its read state (a Chatroom counts it from
        # its member rows, decision_a6bebf4ac283) carries its own unread.
        own = str(entry.get("key") or "").startswith(own_read_state)
        entry["unread"] = bool(raw.get("unread")) if own else row["unread"]
        entry["muted"] = bool(raw.get("muted")) if own else bool(row.get("muted"))
        entry["attention_unread"] = bool(entry["unread"] and (
            raw.get("attention_unread", True) if own else not entry["muted"]
        ))
        entry["read_revision"] = row["read_revision"]
        entry["dismissed_through"] = row["dismissed_through"]
        public_entries.append(entry)
    newest_first(public_entries, pinned_first=True)
    signature_payload = [
        {
            key: entry.get(key)
            for key in (
                "key",
                "title",
                "subtitle",
                "surface_label",
                "url",
                "updated_at",
                "status",
                "intake_state",
                "account_id",
                "sprite_index",
                "sprite_rarity",
                "avatar_url",
                "completion_signature",
                "unread", "read_revision",
                "section", "pinned",
                "unread_count", "muted", "attention_unread", "unread_mention_count", "unread_mentions",
            )
        }
        for entry in public_entries
    ]
    content_signature = canonical_json_digest(signature_payload)[:24]
    rows = read_state.get("rows") if isinstance(read_state, dict) else None
    return {
        "schema": SCHEMA,
        "entries": public_entries,
        **summarize_entries(public_entries),
        "content_signature": content_signature,
        # The newest row this snapshot saw: a browser keeps a later change of
        # a conversation the summary leaves out (portal_conversation_store.js).
        "read_revision": max((row["read_revision"] for row in (rows or {}).values()), default=0),
    }
