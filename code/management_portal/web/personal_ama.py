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


def provision(username: str) -> dict[str, Any]:
    """Ensure the User's Ask Me Anything and entry; repeated calls change nothing."""
    from ..society_service import get_society_service
    from .portal_ui_state import get_portal_ui_state_store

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
    from ..permission_system import personal_ama
    from .portal_ui_state import get_portal_ui_state_store
    from ..resources.collaboration_registry import CollaborationDescriptorStore
    from ..society_service.personal_assistant import NAMESPACE as assistant_namespace

    clean = str(resident_id or "").strip()
    owner = personal_ama.owner_of(clean)
    if not owner:
        return ""
    store = get_portal_ui_state_store()
    # The facade is the entry once the Family exists; before that, the AMA.
    entry = _entry_resident((assistant_namespace, NAMESPACE),
                            lambda namespace: (store.get(owner, namespace, KEY) or {}).get("value"))
    if clean != entry:
        return ""
    try:
        return str(CollaborationDescriptorStore().get(clean).get("title") or "")
    except (KeyError, ValueError):
        return ""


def public_entry_titles(resident_ids):
    """Only the current primary entry for an owner may publish its title."""
    from .portal_ui_state import get_portal_ui_state_store
    from ..resources.collaboration_registry import CollaborationDescriptorStore
    from ..society_service.personal_assistant import NAMESPACE as assistant_namespace

    records = CollaborationDescriptorStore().resident_descriptors(resident_ids)
    owners = {rid: str(record["attributes"].get("personal_owner_id") or "").strip()
              for rid, record in records.items()}
    owners = {rid: owner for rid, owner in owners.items() if owner}
    if not owners:
        return {}
    namespaces = (assistant_namespace, NAMESPACE)
    values = get_portal_ui_state_store().values_for_actors(set(owners.values()), namespaces, KEY)
    titles = {}
    for rid, owner in owners.items():
        if rid == _entry_resident(namespaces, lambda namespace: values.get((owner, namespace))):
            titles[rid] = records[rid]["title"]
    return titles


def provision_account(username: str) -> dict[str, Any]:
    """Account creation or login committed; retry provision without blocking access."""
    try:
        return provision(username)
    except Exception as exc:  # noqa: BLE001 - the next successful login retries the same operation
        logger.exception("Ask Me Anything provisioning failed for %s", username)
        return {"error": str(exc) or type(exc).__name__}


def provision_session(username: str) -> threading.Thread | None:
    """A page opened with an existing session finishes the setup in the background.

    Sessions last up to 30 days, so waiting for the next login would leave
    users without their personal assistant for weeks. Each process checks a
    User once; a failure is retried on a later page after SESSION_RETRY_SECONDS.
    """
    now = time.monotonic()
    with _session_lock:
        if not username or now < _session_next_attempt.get(username, 0.0):
            return None
        _session_next_attempt[username] = float("inf")
    thread = threading.Thread(target=_provision_session, args=(username,), name="personal-assistant-session", daemon=True)
    thread.start()
    return thread


def personal_assistant_target(username: str) -> dict[str, str]:
    """The User's personal assistant facade, checked the way the page checks it.

    Reads the User's personal-assistant entry and confirms, as the User, that
    the facade is readable and belongs to the entry's Lineage; {} when the
    assistant is not ready. A missing entry gets the same idempotent setup the
    pages run, at most once per SESSION_RETRY_SECONDS for each User.
    """
    from ..hatg import isa_client
    from ..society_service.personal_assistant import NAMESPACE as assistant_namespace
    from .portal_ui_state import get_portal_ui_state_store

    store = get_portal_ui_state_store()
    entry = store.get(username, assistant_namespace, KEY)
    if entry is None:
        now = time.monotonic()
        with _session_lock:
            if not username or now < _session_next_attempt.get(username, 0.0):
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


def _provision_session(username: str) -> None:
    from ..society_service.personal_assistant import NAMESPACE as assistant_namespace
    from .portal_ui_state import get_portal_ui_state_store

    try:
        # The entry is written last, so its presence means setup already finished.
        if get_portal_ui_state_store().get(username, assistant_namespace, KEY) is not None:
            return
        if "error" not in provision_account(username):
            return
    except Exception:  # Background setup retries after an unavailable UI state read.
        logger.exception("Personal assistant UI state read failed for %s", username)
    with _session_lock:
        _session_next_attempt[username] = time.monotonic() + SESSION_RETRY_SECONDS
