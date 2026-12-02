"""The resource index service: its default adapters, its change notifications and the process-wide index."""
from __future__ import annotations

from management_common.feature_contributions import contributions
from management_common.runtime_configuration import configuration

import threading
from typing import Any, Iterable

from management_common.text_values import stripped_text
from management_portal.resources.index_runtime import ResourceIndexRuntime
from management_portal.notifications import (
    get_notification_publisher,
    resource_projection_subject,
)

from management_portal.resources.resource_index_adapters import ResourceAdapter
from management_portal.resources.resource_index_knowledge import ProjectKnowledgeAdapter, SkillPackageAdapter
from management_portal.society_service.shared.resource_index_refresh import AdapterLayer
from management_portal.workbench.integration.resource_index_registries import ProjectRegistryAdapter, CollaborationRegistryAdapter, ResourceRegistryAdapter, DeviceRegistryAdapter, SavedSearchAdapter, WorkbenchAdapter, KnowledgeTagsRegistryAdapter, MailboxTodoAdapter
from management_portal.society_service.shared.resource_index_store import IndexStore


DEFAULT_ADAPTERS = (
    WorkbenchAdapter,
    ProjectKnowledgeAdapter,
    SkillPackageAdapter,
    ProjectRegistryAdapter,
    KnowledgeTagsRegistryAdapter,
    CollaborationRegistryAdapter,
    ResourceRegistryAdapter,
    DeviceRegistryAdapter,
    SavedSearchAdapter,
    MailboxTodoAdapter,
)


def _publish_projection_change(adapter: str, result: dict[str, Any], resource_types=()) -> None:
    if not configuration().owns_service('resource'):
        return
    changed_ids = sorted(
        {
            stripped_text(resource_id)
            for resource_id in [
                *(result.get("upserted_ids") or []),
                *(result.get("deleted_ids") or []),
            ]
            if stripped_text(resource_id)
        }
    )
    snapshot_required = len(changed_ids) > 128
    get_notification_publisher().publish(
        resource_projection_subject(adapter),
        {
            "kind": "projection_updated",
            "adapter": adapter,
            "upserted": int(result.get("upserted") or 0),
            "deleted": int(result.get("deleted") or 0),
            "resource_ids": [] if snapshot_required else changed_ids,
            "snapshot_required": snapshot_required,
            "resource_types": list(resource_types),
        },
    )


class ResourceIndexService(ResourceIndexRuntime):
    def __init__(
        self,
        *,
        store: IndexStore | None = None,
        adapters: Iterable[ResourceAdapter] | None = None,
        start_worker: bool = True,
    ) -> None:
        store_instance = store or IndexStore()
        selected_adapters = (
            list(adapters)
            if adapters is not None
            else [adapter() for adapter in (
                *DEFAULT_ADAPTERS[:3],
                *(adapter for _feature, adapters in contributions("resource.index_adapters")
                  for adapter in adapters),
                *DEFAULT_ADAPTERS[3:],
            )]
        )
        types_by_adapter = {adapter.name: sorted(getattr(adapter, "resource_types", ())) for adapter in selected_adapters}
        if adapters is None:
            store_instance.discard_inactive_adapters(
                adapter.name for adapter in selected_adapters
            )
        super().__init__(
            store=store_instance,
            adapters=selected_adapters,
            adapter_layer_factory=AdapterLayer,
            start_worker=start_worker,
            on_projection_changed=lambda adapter, result: _publish_projection_change(
                adapter, result, types_by_adapter.get(adapter, ())),
        )


_SERVICE_LOCK = threading.Lock()
_SERVICE: ResourceIndexService | None = None


def readonly_authorization_snapshot() -> dict[str, Any]:
    """Persisted facts for previews; deliberately bypass the service singleton."""
    return IndexStore.readonly_authorization_snapshot()


def get_service() -> ResourceIndexService:
    global _SERVICE
    if _SERVICE is None:
        with _SERVICE_LOCK:
            if _SERVICE is None:
                _SERVICE = ResourceIndexService()
    return _SERVICE
