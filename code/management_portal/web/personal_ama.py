"""Every User gets an Ask Me Anything with the account (decision_bd5217d08c09).

SocietyService creates the personal Lineage and its leader Resident in the
User's name; Portal then points the User's personal entry at that leader
unless the User already has an entry.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

from .views.resident_sidebar_backend import PERSONAL_AMA_UI_NAMESPACE as NAMESPACE, invalidate_snapshot_cache

logger = logging.getLogger(__name__)

KEY = "primary"
TITLE = "Ask Me Anything"
SESSION_RETRY_SECONDS = 600

_session_lock = threading.Lock()
_session_next_attempt: dict[str, float] = {}
_session_active: set[str] = set()


def provision(username: str) -> dict[str, Any]:
    """Ensure the User's Ask Me Anything and entry; repeated calls change nothing."""
    from ..society_service import get_society_service
    from ..identity.presentation_store import get_portal_ui_state_store

    service = get_society_service().lineage
    result = dict(service.ensure_personal_ama(username, username))
    store = get_portal_ui_state_store()
    with store.association_lock(username, NAMESPACE, KEY):
        entries = store.list(username, NAMESPACE)
        entry = next((item for item in entries if item["key"] == KEY), entries[0] if entries else None)
        associated = entry is None
        if associated:
            store.put(username, NAMESPACE, KEY, {
                "resident_id": result["resident_id"], "lineage_id": result["lineage_id"],
                "presentation": {"kind": "personal-ama", "title": TITLE},
            })
            entry = {"value": {"resident_id": result["resident_id"]}}
    assistant = dict(service.ensure_personal_assistant(username, entry["value"]["resident_id"], username))
    from ..society_service.personal_assistant import NAMESPACE as assistant_namespace
    with store.association_lock(username, assistant_namespace, KEY):
        value = {**assistant, "presentation": {"kind": "personal-assistant"}}
        previous = store.get(username, assistant_namespace, KEY)
        assistant_associated = previous is None or previous["value"] != value
        if assistant_associated:
            store.put(username, assistant_namespace, KEY, value)
    if associated or assistant_associated:
        invalidate_snapshot_cache()
    return {**result, "associated": associated, "personal_assistant": assistant}


def _entry_resident(namespaces, read_value):
    for namespace in namespaces:
        resident = str((read_value(namespace) or {}).get("resident_id") or "")
        if resident:
            return resident
    return ""


def public_entry_title(resident_id: str) -> str:
    """The name of a User's personal assistant entry, which every signed-in viewer may see.

    A personal AMA stays its owner's (decision_bd5217d08c09); only the name of
    the Resident the owner's entry opens — the personal assistant facade, or the
    personal AMA before its Family exists — is public, like every avatar, so
    others can tell whose assistant it is.  Any other Resident gets "".
    """
    clean = str(resident_id or "").strip()
    return public_entry_titles([clean]).get(clean, "")


def public_entry_titles(resident_ids):
    """Only the current primary entry for an owner may publish its title."""
    from ..identity.presentation_store import get_portal_ui_state_store
    from ..resources import get_resource_service
    from ..society_service.personal_assistant import NAMESPACE as assistant_namespace

    records = get_resource_service().personal_entry_candidates(list(resident_ids))
    if not records:
        return {}
    namespaces = (assistant_namespace, NAMESPACE)
    values = get_portal_ui_state_store().values_for_actors({item["owner"] for item in records.values()}, namespaces, KEY)
    titles = {}
    for rid, record in records.items():
        owner = record["owner"]
        if rid == _entry_resident(namespaces, lambda namespace: values.get((owner, namespace))):
            titles[rid] = record["title"]
    return titles


def provision_account(username: str) -> dict[str, Any]:
    """Account creation or login committed; retry provision without blocking access."""
    from management_common.projection_receipts import independent_projection_scope

    try:
        with independent_projection_scope():
            return provision(username)
    except Exception as exc:  # noqa: BLE001 - the next successful login retries the same operation
        logger.exception("Ask Me Anything provisioning failed for %s", username)
        return {"error": str(exc) or type(exc).__name__}


def provision_session(username: str, *, login: bool = False) -> threading.Thread | None:
    """Join, login and page load share one background check per user.

    A real login retries failed setup immediately and repairs an existing
    binding. Routine page reads keep their original per-process backoff.
    """
    with _session_lock:
        if not username or username in _session_active:
            return None
        if not login and time.monotonic() < _session_next_attempt.get(username, 0.0):
            return None
        _session_active.add(username)
    try:
        thread = threading.Thread(target=_provision_session, args=(username, login),
                                  name="personal-assistant-session", daemon=True)
        thread.start()
        return thread
    except RuntimeError:
        # An already committed account/session must still reach the browser.
        logger.exception("Personal assistant background setup unavailable")
        with _session_lock:
            _session_active.discard(username)
            _session_next_attempt.pop(username, None)
        return None


def personal_assistant_target(username: str) -> dict[str, str]:
    """The User's personal assistant facade, checked the way the page checks it.

    Reads the User's personal-assistant entry and confirms, as the User, that
    the facade is readable and belongs to the entry's Lineage; {} when the
    assistant is not ready. A missing entry gets the same idempotent setup the
    pages run, at most once per SESSION_RETRY_SECONDS for each User.
    """
    from ..hatg import isa_client
    from ..society_service.personal_assistant import NAMESPACE as assistant_namespace
    from ..identity.presentation_store import get_portal_ui_state_store

    store = get_portal_ui_state_store()
    entry = store.get(username, assistant_namespace, KEY)
    if entry is None:
        now = time.monotonic()
        with _session_lock:
            if not username or username in _session_active or now < _session_next_attempt.get(username, 0.0):
                return {}
            _session_next_attempt[username] = now + SESSION_RETRY_SECONDS
        if "error" in provision_account(username):
            return {}
        entry = store.get(username, assistant_namespace, KEY)
        if entry is None:
            return {}
    value = entry.get("value") if isinstance(entry.get("value"), dict) else {}
    resident_id = str(value.get("resident_id") or "")
    lineage_id = str(value.get("lineage_id") or "")
    if not resident_id.startswith("resident_") or not lineage_id.startswith("lineage_"):
        return {}
    try:
        resident = isa_client.call(username, "GetResident", {"resident_id": resident_id}).get("resident") or {}
    except Exception as exc:  # noqa: BLE001 - an unreadable facade is an unavailable entry
        logger.warning("Personal assistant target unavailable (%s)", type(exc).__name__)
        return {}
    if str(resident.get("lineage_id") or "") != lineage_id:
        return {}
    return {"resident_id": resident_id, "lineage_id": lineage_id,
            "family_id": str(value.get("family_id") or ""),
            # The entry shows the facade's own name, the one its owner gives it.
            "title": str(resident.get("title") or resident.get("lineage_title") or "")}


def _provision_session(username: str, login: bool) -> None:
    ready = False
    try:
        from ..society_service.personal_assistant import NAMESPACE as assistant_namespace
        from ..identity.presentation_store import get_portal_ui_state_store

        # The entry is written last. Page opens skip setup if it is present.
        ready = not login and get_portal_ui_state_store().get(username, assistant_namespace, KEY) is not None
        if not ready:
            ready = "error" not in provision_account(username)
    except Exception:
        logger.exception("Personal assistant setup failed for %s", username)
    finally:
        with _session_lock:
            _session_active.discard(username)
            _session_next_attempt[username] = float("inf") if ready else time.monotonic() + SESSION_RETRY_SECONDS
