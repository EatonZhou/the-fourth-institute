"""What a batch of Portal change notifications tells one subscriber.

The Portal's change stream (``/api/events``) gives each subscriber
the targets that changed in the domains it follows.  ``PortalChanges`` sorts
the notifications by domain (``add``), keeps only what the subscriber may
read (``authorize``) and builds the payload it receives (``payload``).
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from management_portal.notifications import Notification
from management_portal.notifications.subjects import ChangeSubject

LOGGER = logging.getLogger(__name__)


_RESOURCE_READS = {
    "article_files": ("ListArticleFiles", "article_id"),
    "article_comments": ("ListArticleComments", "article_id"),
    "repo_files": None,
}
_RESIDENT_READS = {
    "watchboard": ("GetResidentWatchboard", "resident_id"),
    "subagent-steps": ("GetSubagentRun", "resident_id"),
}
_SUMMARY_READS = {
    ("account_quota", "current"): "GetAgentStatusSummary",
    ("home_status", "disk"): "GetDeviceStatus",
    ("home_status", "gpu"): "GetDeviceStatus",
    ("home_status", "drive"): "GetDeviceStatus",
    ("home_status", "usage"): "GetAgentUsageSummary",
    ("home_status", "accounts"): "GetAgentStatusSummary",
    ("home_status", "scheduled"): "GetScheduledTriggerOverview",
}
_SCHEDULE_READS = {"GetLineage", "GetComponentRuntime", "ListTriggerPaths", "ListScriptRuns"}
_RESIDENT_SCOPES = {
    "identity", "runtime", "runtime_settings", "projection", "family_preferences",
    "session_restart", "conversation", "activity",
}
# Only these projections may rely on the publisher's audience alone. The page
# rechecks access to the actual data on refresh.
_PUBLIC_PROJECTIONS = {"notice-board", "paper", "semantic-search", "wall"}
_ADDRESSED_PROJECTIONS = {"agent-conversation-index", "chatroom", "research-map", "resident-view-state"}
_SNAPSHOTS = {"active-agents", "token-usage"}


def _requires_read(change: ChangeSubject) -> bool:
    return (
        change.topic in _RESOURCE_READS or change.topic in _RESIDENT_READS
        or (change.topic, change.target_id) in _SUMMARY_READS
        or (change.topic == "user_todos" and change.target_id == "current")
    )


def subscribed_change(notification: Notification, domains: set[str] | None = None) -> ChangeSubject | None:
    """Shared admission rule for live delivery and batches read without a subscription."""
    change = notification.change
    if change is None or change.kind == "reconnected":
        return change
    if domains is not None and change.domain not in domains:
        return None
    topic = change.topic
    if change.domain == "resident" and topic not in _RESIDENT_SCOPES:
        return None
    if change.domain == "projection" and not (
        topic in _PUBLIC_PROJECTIONS or topic in _ADDRESSED_PROJECTIONS
        or _requires_read(change)
        or (topic in _SNAPSHOTS and change.target_id == "snapshot")
    ):
        return None
    return change


class ChangeSubscription:
    """Select notification candidates before per-subscriber authorization."""
    def __init__(self, domains: set[str], resident_ids: set[str]):
        supported = {"execution", "resource", "resident", "lineage", "projection", "task"}
        self.domains = supported.intersection(domain.lower() for domain in domains) if domains else supported
        self.resident_ids = resident_ids

    def accepts(self, notification: Notification) -> bool:
        change = subscribed_change(notification, self.domains)
        if change is None:
            return False
        if change.domain == "projection" and change.topic in _RESIDENT_READS:
            return change.target_id in self.resident_ids
        if change.domain != "resident" or change.topic != "conversation":
            return True
        if change.target_id in self.resident_ids:
            return True
        event = notification.payload.get("event")
        return (
            notification.payload.get("kind") == "conversation_event"
            and isinstance(event, dict)
            and event.get("resident_id") == change.target_id
            and event.get("event_type") == "resident.state.changed"
        )


class PortalChanges:
    def __init__(self, actor: str, domains: set[str], *, on_active_agents_snapshot: Callable[[bool], None]) -> None:
        self.actor = actor
        self.domains = domains
        self.on_active_agents_snapshot = on_active_agents_snapshot
        self.snapshot_required = False
        self.candidates: dict[str, set[str]] = {
            "execution": set(),
            "resident": set(),
            "lineage": set(),
            "projection": set(),
        }
        self.projection_candidates: dict[str, set[str]] = {}
        self.projection_fields: dict[str, dict[str, set[str]]] = {}
        self.projection_details: dict[str, dict[str, dict[str, object]]] = {}
        self.ui_invalidations: dict[str, dict[str, set[str]]] = {}
        self.scheduled_sources: set[tuple[str, str, str]] = set()
        self.task_ids = set()
        self.visible_tasks = []
        self.unscoped_resource_change = False
        self.resource_projection_candidates: dict[str, set[str]] = {}
        self.resource_projection_snapshots: set[str] = set()
        self.resource_projection_snapshot_types: dict[str, set[str] | None] = {}
        self.resource_projection_changes: dict[str, list[str]] = {}
        self.resident_events: list[dict[str, object]] = []
        self.visible_resident_events: list[dict[str, object]] = []
        self.resident_changes: dict[str, set[str]] = {}
        self.lineage_definition_changes: set[str] = set()
        self.changed_domains: set[str] = set()

    def add(self, notification: Notification) -> None:
        change = subscribed_change(notification, self.domains)
        if change is None:
            return
        if change.kind == "reconnected":
            self.snapshot_required = True
            return
        domain = change.domain
        if domain == "task":
            key = (notification.payload.get("kind"), notification.payload.get("task_id"))
            if all(isinstance(value, str) and value for value in key):
                self.task_ids.add(key)
            return
        if domain == "execution":
            self._add_execution(notification.payload, change)
        elif domain == "projection":
            self._add_projection(notification.payload, change)
        elif domain in {"resident", "lineage"}:
            self._add_collaboration(notification.payload, change)
        elif domain == "resource":
            self._add_resource(notification.payload, change)

    def _add_execution(self, payload: dict, change: ChangeSubject) -> None:
        event_actor = str(payload.get("actor") or "")
        if not event_actor or event_actor.casefold() != self.actor.casefold():
            return
        self.candidates["execution"].add(change.target_id)
        self.changed_domains.add("execution")

    def _add_projection(self, payload: dict, change: ChangeSubject) -> None:
        projection, target_id = change.topic, change.target_id
        if not self._addressed_to_actor(payload, required=projection in _ADDRESSED_PROJECTIONS):
            return
        if _requires_read(change):
            # Mailbox ownership uses exact principal IDs, including case. An
            # unaddressed todo event cannot establish the owner of this list.
            if projection == "user_todos" and payload.get("actor") != self.actor:
                return
            if (projection, target_id) == ("home_status", "scheduled"):
                lineage = payload.get("lineage_id")
                if lineage:
                    read = payload.get("source_read")
                    resident = payload.get("resident_id", "")
                    if isinstance(lineage, str) and isinstance(read, str) and read in _SCHEDULE_READS and isinstance(resident, str):
                        self.scheduled_sources.add((lineage, read, resident))
                    return
                if payload.get("actor") != self.actor:
                    return
            targets = self.ui_invalidations.setdefault(projection, {})
            fields = targets.setdefault(target_id, set())
            fields.update(payload.get("fields") or ())
            return
        if projection == "active-agents":
            self.on_active_agents_snapshot(payload.get("scope") == "runtime")
        self.candidates["projection"].add(target_id)
        self._add_projection_target(payload, projection, target_id)
        self.changed_domains.add("projection")

    def _addressed_to_actor(self, payload: dict[str, Any], *, required: bool) -> bool:
        """A declared audience must never degrade into a broadcast."""
        if "actors" in payload:
            actors = payload["actors"]
            return isinstance(actors, list) and any(
                isinstance(item, str) and item.strip().casefold() == self.actor.casefold()
                for item in actors
            )
        if "actor" not in payload:
            return not required
        event_actor = str(payload.get("actor") or "")
        return bool(event_actor) and event_actor.casefold() == self.actor.casefold()

    def _add_projection_target(self, payload: dict[str, Any], projection: str, target_id: str) -> None:
        self.projection_candidates.setdefault(projection, set()).add(
            target_id
        )
        fields = payload.get("fields")
        if isinstance(fields, list):
            target_fields = self.projection_fields.setdefault(
                projection,
                {},
            ).setdefault(target_id, set())
            target_fields.update(
                str(field).strip()
                for field in fields
                if str(field).strip()
            )
        details = payload.get("details")
        if isinstance(details, dict) and details:
            target_details = self.projection_details.setdefault(
                projection,
                {},
            ).setdefault(target_id, {})
            target_details.update(details)

    def _add_collaboration(self, payload: dict, change: ChangeSubject) -> None:
        target_id = change.target_id
        self.candidates[change.domain].add(target_id)
        if change.domain == "lineage":
            # A mixed batch must still refresh names and access, in either order.
            if change.kind != "runtime":
                self.lineage_definition_changes.add(target_id)
            return
        scopes = self.resident_changes.setdefault(target_id, set())
        scopes.add(change.topic)
        if change.topic == "identity" and payload.get("kind") == "deleted":
            scopes.add("deleted")
        event = payload.get("event")
        if (
            change.topic == "conversation" and payload.get("kind") == "conversation_event"
            and isinstance(event, dict) and event.get("resident_id") == target_id
        ):
            self.resident_events.append(dict(event))

    def _add_resource(self, payload: dict, change: ChangeSubject) -> None:
        if change.topic == "projection":
            adapter = change.target_id
            resource_ids = {
                str(item or "").strip()
                for item in payload.get("resource_ids") or []
                if str(item or "").strip()
            }
            if payload.get("snapshot_required") or not resource_ids:
                self.resource_projection_snapshots.add(adapter)
                types = {item for item in payload.get("resource_types") or []
                         if isinstance(item, str) and item}
                previous = self.resource_projection_snapshot_types.get(adapter, set())
                self.resource_projection_snapshot_types[adapter] = previous | types if previous is not None and types else None
            else:
                self.resource_projection_candidates.setdefault(adapter, set()).update(
                    resource_ids
                )
            return
        self.unscoped_resource_change = True
        self.changed_domains.add("resource")
        if change.topic in {"resident", "lineage"}:
            self.candidates[change.topic].add(change.target_id)

    def authorize(self, visible_task_changes: Callable, *, can_read_watchboard: Callable, browser_session: bool = False) -> None:
        """Keep the Residents, Lineages, conversations and resources the subscriber may read.

        A failed permission lookup discloses nothing and asks for a snapshot.
        """
        if self.task_ids:
            try:
                self.visible_tasks = visible_task_changes(self.actor, self.task_ids)
            except Exception:
                LOGGER.warning("Cannot authorize task changes", exc_info=True)
                self.snapshot_required = True
            if self.visible_tasks:
                self.changed_domains.add("task")
        self._authorize_ui_invalidations(browser_session, can_read_watchboard)
        self._authorize_collaboration()
        self._authorize_resident_events()
        self._authorize_resource_projections()

    def _authorize_ui_invalidations(self, browser_session: bool, can_read_watchboard: Callable) -> None:
        if not self.ui_invalidations and not self.scheduled_sources:
            return
        from management_portal import permission_system
        if self.scheduled_sources and browser_session:
            try:
                lineages = permission_system.readable_ids(
                    "GetLineage", "lineage_id", {scope for scope, _, _ in self.scheduled_sources}, actor=self.actor,
                )
                def visible_source(scope, read, resident):
                    if scope not in lineages:
                        return False
                    if read != "GetLineage" and not permission_system.allows(self.actor, read, {"lineage_id": scope}):
                        return False
                    return not resident or (
                        permission_system.allows(self.actor, "GetResident", {"resident_id": resident})
                        and permission_system.allows(self.actor, "ListResidentStates", {"resident_ids": [resident]})
                    )

                if any(visible_source(*source) for source in self.scheduled_sources):
                    self.ui_invalidations.setdefault("home_status", {}).setdefault("scheduled", set()).add("schedule")
            except Exception:
                LOGGER.warning("Cannot authorize schedule change", exc_info=True)
                self.snapshot_required = True
        for topic, targets in self.ui_invalidations.items():
            try:
                if topic in _RESOURCE_READS:
                    allowed = permission_system.permitted_ids(self.actor, "ResolveResource", "address", targets)
                    read = _RESOURCE_READS[topic]
                    if read and allowed:
                        allowed &= permission_system.readable_ids(*read, allowed, actor=self.actor)
                elif topic in _RESIDENT_READS:
                    allowed = permission_system.readable_ids(*_RESIDENT_READS[topic], targets, actor=self.actor)
                    if topic == "watchboard":
                        allowed = {target for target in allowed if can_read_watchboard(target, self.actor)}
                elif topic == "user_todos":
                    args = {"resource_type": "mailbox_todo", "user_id": self.actor, "limit": 500}
                    allowed = {"current"} if permission_system.allows(self.actor, "SearchResources", args) else set()
                else:
                    allowed = {
                        target for target in targets
                        if (instruction := _SUMMARY_READS.get((topic, target)))
                        and (instruction not in {"GetAgentUsageSummary", "GetScheduledTriggerOverview"} or browser_session)
                        and permission_system.allows(self.actor, instruction)
                    }
            except Exception:
                LOGGER.warning("Cannot authorize UI projection %s", topic, exc_info=True)
                self.snapshot_required = True
                continue
            for target in targets.keys() & allowed:
                self.candidates["projection"].add(target)
                self._add_projection_target({"fields": list(targets[target])}, topic, target)
                self.changed_domains.add("projection")

    def _authorize_collaboration(self) -> None:
        candidates = self.candidates
        if not candidates["resident"] | candidates["lineage"]:
            return
        try:
            from management_portal.permission_system import readable_ids
            for domain, instruction in (("resident", "GetResident"), ("lineage", "GetLineage")):
                if candidates[domain]:
                    candidates[domain] = readable_ids(instruction, domain + "_id", candidates[domain], actor=self.actor)
        except Exception:
            LOGGER.warning("Change feed of %s: collaboration permissions unreadable; a snapshot is required",
                           self.actor, exc_info=True)
            candidates["resident"] = set()
            candidates["lineage"] = set()
            self.snapshot_required = True
        for domain in ("resident", "lineage"):
            if candidates[domain] and domain in self.domains:
                self.changed_domains.add(domain)
        # Deletion or a permission change can remove an identity from the
        # authorization results above. Existing Editors still need to revalidate their own
        # targets; disclose no removed/private identity to other subscribers.
        if "resident" in self.domains and any(
            "identity" in scopes and resident_id not in candidates["resident"]
            for resident_id, scopes in self.resident_changes.items()
        ):
            self.snapshot_required = True

    def _authorize_resident_events(self) -> None:
        eligible = self.candidates["resident"].intersection(
            str(event.get("resident_id") or "") for event in self.resident_events
        )
        if not eligible or "resident" not in self.domains:
            self.visible_resident_events = []
            return
        try:
            from management_portal.permission_system import readable_ids
            conversation_ids = readable_ids("GetConversation", "resident_id", eligible, actor=self.actor)
        except Exception:
            LOGGER.warning("Change feed of %s: Conversation permissions unreadable; a snapshot is required",
                           self.actor, exc_info=True)
            conversation_ids = set()
            self.snapshot_required = True
        self.visible_resident_events = [
            event for event in self.resident_events
            if str(event.get("resident_id") or "") in eligible
            and str(event.get("resident_id") or "") in conversation_ids
        ]

    def _authorize_resource_projections(self) -> None:
        resource_projection_ids = sorted({
            resource_id
            for resource_ids in self.resource_projection_candidates.values()
            for resource_id in resource_ids
        })
        if resource_projection_ids:
            try:
                from management_portal.permission_system import readable_ids
                readable = readable_ids("ResolveResource", "address", resource_projection_ids, actor=self.actor)
            except Exception:
                LOGGER.warning("Change feed of %s: resource permissions unreadable; their projections need snapshots",
                               self.actor, exc_info=True)
                readable = set()
                self.resource_projection_snapshots.update(self.resource_projection_candidates)
                for adapter in self.resource_projection_candidates:
                    self.resource_projection_snapshot_types[adapter] = None
            for adapter, resource_ids in self.resource_projection_candidates.items():
                visible_ids = sorted(resource_ids & readable)
                if visible_ids:
                    self.resource_projection_changes[adapter] = visible_ids
        if self.resource_projection_changes or self.resource_projection_snapshots:
            self.changed_domains.add("resource")

    @property
    def inbox_changed(self) -> bool:
        """Whether the subscriber's cached inbox (Agent conversation index) is stale."""
        return "agent-conversation-index" in self.projection_candidates or self.snapshot_required

    def payload(self) -> dict:
        domains = self.domains
        runtime_only = self.candidates["lineage"] - self.lineage_definition_changes if "lineage" in domains else set()
        return {
            "domains": sorted(self.changed_domains),
            **({"runtime_only_lineages": sorted(runtime_only)} if runtime_only else {}),
            **({"task_changes": self.visible_tasks} if self.visible_tasks else {}),
            "changed": {
                domain: sorted(resource_ids)
                for domain, resource_ids in self.candidates.items()
                if resource_ids and domain in domains
            },
            "projections": {
                projection: sorted(target_ids)
                for projection, target_ids in sorted(self.projection_candidates.items())
                if target_ids
            },
            "projection_changes": {
                projection: {
                    target_id: sorted(
                        self.projection_fields.get(projection, {}).get(target_id, set())
                    )
                    for target_id in sorted(target_ids)
                }
                for projection, target_ids in sorted(self.projection_candidates.items())
                if target_ids
            },
            "projection_details": {
                projection: {
                    target_id: dict(details)
                    for target_id, details in sorted(target_details.items())
                    if details
                }
                for projection, target_details in sorted(self.projection_details.items())
                if target_details
            },
            "resource_projection_changes": {
                adapter: resource_ids
                for adapter, resource_ids in sorted(
                    self.resource_projection_changes.items()
                )
            },
            "unscoped_resource_change": self.unscoped_resource_change,
            "resource_projection_snapshots": sorted(self.resource_projection_snapshots),
            "resource_projection_snapshot_types": {
                adapter: sorted(types) for adapter, types in sorted(self.resource_projection_snapshot_types.items())
                if types
            },
            "resident_events": self.visible_resident_events,
            "resident_changes": {
                resident_id: sorted(scopes)
                for resident_id, scopes in sorted(self.resident_changes.items())
                if resident_id in self.candidates["resident"] and "resident" in domains
            },
            "snapshot_required": self.snapshot_required,
        }
