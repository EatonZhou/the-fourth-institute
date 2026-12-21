"""Actor-scoped Web projections and invalidation from the Portal change stream."""
from __future__ import annotations

from contextvars import copy_context

from management_portal.web.views import agent_status_backend, resident_sidebar_backend; from management_portal.society_service.workflow import scheduled_triggered_monitor
from .read_cache import ProjectionCache
from management_portal.society_service import get_society_service

_ACTIVE_AGENTS_CACHE_TTL_SECONDS = 5.0
_ACTIVE_AGENTS_COLD_WAIT_SECONDS = 1.0


def _scheduled_snapshot_ready(actor):
    from management_portal.notifications import publish_projection_change
    if actor:
        publish_projection_change("home_status", "scheduled", actor=actor, fields=["ready"])


_SCHEDULED_TRIGGERED_READ_CACHE = ProjectionCache(30.0, on_ready=_scheduled_snapshot_ready)
_AGENT_CONVERSATION_READ_CACHE = ProjectionCache(2.0, stale_retention_seconds=0)
_ACTIVE_AGENTS_CACHE = ProjectionCache(_ACTIVE_AGENTS_CACHE_TTL_SECONDS)


def memory_diagnostics() -> dict:
    return {name: cache.diagnostics() for name, cache in (
        ('inbox', _AGENT_CONVERSATION_READ_CACHE), ('scheduled', _SCHEDULED_TRIGGERED_READ_CACHE),
        ('active_agents', _ACTIVE_AGENTS_CACHE))}


def _cached_agent_status_summary(actor: str) -> dict:
    # The backend owns the atomic snapshot and schedules its refresh.
    return agent_status_backend.get_agent_status_summary(str(actor or ""))


def _cached_scheduled_triggered_status(actor: str, *, fresh: bool = False, refresh: bool = False) -> dict:
    context = copy_context()
    def build() -> dict:
        try:
            return scheduled_triggered_monitor.get_scheduled_triggered_status(str(actor or ""))
        except Exception as exc:
            return {"status": "error", "loaded": False, "items": [], "error": str(exc)}

    if refresh and not fresh:
        _SCHEDULED_TRIGGERED_READ_CACHE.expire(actor)
    if fresh:
        # An explicit post-mutation read must neither return a cached plan nor
        # join a rebuild that began before the instruction committed.
        return _SCHEDULED_TRIGGERED_READ_CACHE.get(
            str(actor or ""), lambda: context.run(build), allow_stale=False, fresh=True,
        )
    return _SCHEDULED_TRIGGERED_READ_CACHE.get(
        str(actor or ""),
        lambda: context.run(build),
        cold_value={"status": "loading", "loaded": False, "items": []},
        stale_transform=lambda value: {**value, "refreshing": True},
    )


def _invalidate_agent_conversation_cache() -> None:
    # Conversation mutations already carry an authoritative receipt to the
    # initiating browser.  Keep the last committed index available while one
    # background rebuild incorporates the mutation for other tabs.
    _AGENT_CONVERSATION_READ_CACHE.invalidate(preserve_stale=True)


def _forget_cached_inbox(actor: str) -> None:
    # The viewer re-reads the Inbox right after changing a read state; a copy
    # cached before the change would bring the unread mark back. Other
    # viewers' copies do not contain this viewer's read state.
    _AGENT_CONVERSATION_READ_CACHE.discard(lambda key: key[0] == actor)


def _invalidate_active_agents_cache(actor: str, runtime_only: bool) -> None:
    """Coalesce activity changes while the current snapshot is being collected."""

    key = str(actor or "")
    if runtime_only:
        _ACTIVE_AGENTS_CACHE.mark_changed(key)
    else:
        _ACTIVE_AGENTS_CACHE.discard(lambda candidate: candidate == key)


def _cached_active_agents(actor: str) -> dict:
    """Collapse refresh bursts without holding a lock during projection IO."""
    context = copy_context()
    return _ACTIVE_AGENTS_CACHE.get(
        str(actor or ''),
        lambda: context.run(get_society_service().projection.collect_active_agents, actor=str(actor or '')),
        cold_value={"status": "loading", "ready": False, "refreshing": True},
        cold_wait_seconds=_ACTIVE_AGENTS_COLD_WAIT_SECONDS,
        stale_transform=lambda value: {**value, 'refreshing': True},
        stale_error_transform=lambda value, error: {**value, 'status': 'error', 'refreshing': False, 'error': str(error)},
    )


def invalidate_sidebar_projection(notification) -> None:
    subject = str(getattr(notification, "subject", "") or "")
    if subject.endswith(".conversation"):
        _invalidate_agent_conversation_cache()
        return
    if subject.startswith(("portal.execution.", "portal.task.")):
        return
    resident_sidebar_backend.invalidate_snapshot_cache()


def _portal_change_payload(
    actor: str,
    notifications: list,
    domains: set[str],
    browser_session: bool = False,
) -> dict:
    from management_portal.resources.task_reads import visible_changes
    from management_portal.society_service.resident.watchboard_domain import can_read_status
    from management_portal.runtime.portal_changes import PortalChanges, notification_target

    changes = PortalChanges(
        actor, domains, on_active_agents_snapshot=lambda runtime_only: _invalidate_active_agents_cache(actor, runtime_only),
    )
    for notification in notifications:
        changes.add(notification, *notification_target(str(notification.subject or "")))
    changes.authorize(visible_changes, can_read_watchboard=can_read_status, browser_session=browser_session)
    if changes.inbox_changed:
        _forget_cached_inbox(actor)
    return changes.payload()
