"""ResourceService discovery: index queries and gets with current collaboration facts,
warm-up, and routing source changes to the index."""
from __future__ import annotations

from .society_ports import society

import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Iterable

from .access import root_read
from .changes import ResourceChange
from .collaboration_registry import (
    RESOURCE_TYPES as COLLABORATION_RESOURCE_TYPES,
    descriptor_resource_record,
)
from .contracts import ResourceQuery
from .deleted_identity_boundary import deleted_resource_keys
from .errors import ResourceServiceUnavailable
from .timing import lap
from .query import query_records
from .resource_types import batch_deployment

if TYPE_CHECKING:
    from .service import ResourceService


# These roots have a single record supplied by the domain resolver.
RESOLVER_RECORD_TYPES = frozenset({"mailbox_todo", "tool"})


@batch_deployment()
def query(service: "ResourceService", **kwargs: Any) -> dict[str, Any]:
    user_id = kwargs.get("user_id")
    query = ResourceQuery.from_kwargs(kwargs)
    if "mailbox_todo" in query.resource_types:
        if query.resource_types != frozenset({"mailbox_todo"}) or not isinstance(user_id, str) or not user_id:
            raise ValueError("Todo search requires only resource_type=mailbox_todo and user_id")
        supported = {"actor", "resource_types", "user_id", "q", "limit", "offset", "include_attributes"}
        if any(value not in (None, "", (), [], {}, False) for key, value in kwargs.items() if key not in supported):
            raise ValueError("Todo search does not support these filters")
        if not service.resource_types.get("mailbox_todo")["enabled"]:
            return {"resources": [], "total": 0, "pending_count": 0, "next_cursor": None}
        service._ensure_resolvers("mailbox_todo")
        provider = service._resolvers.resolver_for("mailbox_todo")
        if not callable(provider.query):
            raise ResourceServiceUnavailable("Todo resolver does not provide scoped queries")
        return provider.query(actor=query.actor, user_id=user_id, q=query.q, limit=query.limit,
                              offset=query.offset,
                              readable_ids=lambda ids: service._access.readable_ids(ids, actor=query.actor))
    if user_id is not None:
        raise ValueError("user_id is only supported for Mailbox Todo search")
    parsed = None
    if query.q:
        try:
            parsed = service.parse_address(query.q)
        except ValueError:
            pass
    # Routing only needs one state for single-type searches and exact IDs.
    # Keep the store's fresh type and page permission checks after routing.
    requested = query.resource_types | {parsed.resource_type} if parsed else query.resource_types
    if len(requested) == 1:
        kind, = requested
        if not service._identity.is_registered(kind) or not service.resource_types.get(kind)["enabled"]:
            return query_records((), query)
        enabled_types = requested
    else:
        enabled_types = service.resource_types.enabled_types()
    if query.resource_types and not enabled_types.intersection(query.resource_types):
        return query_records((), query)
    if parsed is not None:
        if parsed.resource_type == "mailbox_todo" or parsed.resource_type not in enabled_types:
            return query_records((), query, exact_address=True)
        with root_read(service, query.actor, parsed.root_id):
            try:
                if parsed.resource_type == "tool" and not parsed.suffix:
                    from .providers.tool import ToolRegistryProjection
                    record = service.get(parsed.root_id, actor=query.actor)
                    reference = ToolRegistryProjection().project(record, adapter="resource_registry")
                else:
                    # reference parses the address itself. Keep literal percent escapes intact.
                    reference = service.reference(query.q, actor=query.actor)
            except (KeyError, FileNotFoundError):
                return query_records((), query, exact_address=True)
            return query_records((reference,), query, exact_address=True)
    # Private Todos are discovered only with an explicit owner scope, even in
    # open permission mode; broad catalog queries never expose their snippets.
    # Routing has already consumed any single-pass filters. Pass that same
    # selection to the index, including the values of attribute filters.
    kinds = query.resource_types.intersection(enabled_types) if query.resource_types else enabled_types - {"mailbox_todo"}
    if not kinds:
        return query_records((), query)
    kwargs["resource_types"] = sorted(kinds)
    for key in ("facets", "projects", "statuses"):
        if key in kwargs:
            kwargs[key] = getattr(query, key)
    if "attribute_filters" in kwargs:
        kwargs["attribute_filters"] = query.filters
    return service._index().query(
        records_projector=service._collaboration_descriptors,
        records_projector_types=COLLABORATION_RESOURCE_TYPES,
        **kwargs,
    )


def _visible_collaboration(service, records, actor):
    families = [r for r in records if r["resource_type"] == "family"]
    if families:
        records = [r for r in records if r["resource_type"] != "family"] + society().project_resources(families)
    allowed = [r for r in records if service._access.can_read(r, actor=str(actor or ""))]
    hidden = society().hidden_private_ids(actor, allowed) if allowed else set()
    result = {}
    for record in allowed:
        rid = record["resource_id"]
        if rid not in hidden:
            record["capabilities"] = {name: True for name in ("discover", "read", "manage")}
            record.pop("search_terms", None)
            result[rid] = record
    return result


_reference_records = ContextVar("resource_reference_records", default=None)


def discovery_records(service, grouped, actor):
    """One actor-scoped discovery and deletion check for all requested kinds."""
    lineages = grouped.get("lineage", set())
    if lineages:
        service.resource_types.require("lineage")
    documents, retired = service._collaboration.discovery_batch(grouped)
    records = []
    invalid = set()
    identities = {}
    for rid, raw in documents.items():
        if rid in retired:
            continue
        try:
            descriptor = service._collaboration.normalize(raw, expected_id=rid, _identities=identities)
            records.append(descriptor_resource_record(descriptor))
        except (ValueError, TypeError, KeyError):
            invalid.add(rid)

    # Only missing discovery rows may use an older index. Never fall back
    # for malformed, retired or private roots.
    fallback = set(lineages) - documents.keys() - retired
    if fallback:
        try:
            records.extend(service._index().internal_candidates("lineage", fallback))
        except (OSError, RuntimeError):
            invalid.update(fallback)
    visible = _visible_collaboration(service, records, actor)
    return visible, invalid, documents.keys() | retired | lineages


@contextmanager
def reference_records(service, grouped, actor):
    visible, invalid, known = discovery_records(service, grouped, actor)
    token = _reference_records.set((service, actor, known, visible))
    try:
        yield visible, invalid
    finally:
        _reference_records.reset(token)


def get(service: "ResourceService", resource_id: str, *, actor: str = "") -> dict[str, Any]:
    try:
        resource_types = (service._identity.parse(resource_id).resource_type,)
    except ValueError:
        resource_types = tuple(service._identity.id_exception_types)
    if len(resource_types) == 1 and resource_types[0] in RESOLVER_RECORD_TYPES:
        # The registered resolver owns fresh records and domain privacy;
        # resolve also applies enabled-type and generic read authorization.
        return service.resolve(resource_id, actor=actor)["record"]
    from management_common.feature_contributions import contributions
    authorities = {}
    for _feature, providers in contributions('resource.authoritative_records'):
        for kind, provider in providers.items():
            if kind in authorities:
                raise ValueError(f'multiple authoritative resource providers: {kind}')
            authorities[kind] = provider
    for kind in resource_types:
        if kind not in authorities:
            continue
        record = authorities[kind](resource_id)
        if record is not None:
            if record.get('resource_id') != resource_id or record.get('resource_type') != kind:
                raise ValueError('authoritative resource identity mismatch')
            service._access.authorize_read(record, actor=str(actor or ""))
            return record
    if len(resource_types) == 1 and resource_types[0] in COLLABORATION_RESOURCE_TYPES:
        kind = resource_types[0]
        batch = _reference_records.get()
        if batch and batch[0] is service and batch[1] == actor and resource_id in batch[2]:
            return batch[3][resource_id]
        try:
            descriptor = service._collaboration.get(resource_id)
        except KeyError:
            # An indexed identity may predate its discovery descriptor. A
            # Workspace path is always authoritative, including when absent.
            if kind == "workspace" or deleted_resource_keys([(kind, resource_id)]):
                raise
        else:
            return _visible_collaboration(service, [descriptor_resource_record(descriptor)], actor)[resource_id]
    with root_read(service, actor, resource_id) as read:
        record = service._index().get_resource(
            resource_id,
            resource_types=resource_types,
            actor=actor,
        )
        # Project names share the ID-exception namespace with Users. The index
        # can disambiguate that type, but cannot replace an unavailable Project
        # authority after its optional contribution has been removed.
        if record.get("resource_type") == "project" or record.get("resource_type") in authorities:
            raise KeyError(resource_id)
        service._identity.validate(resource_id, str(record.get("resource_type") or ""))
        record = service._with_collaboration_descriptor(record)
        if record.get("resource_type") == "family":
            current = society().project_resources([record])
            if not current or society().hidden_private_ids(actor, current):
                raise KeyError(resource_id)
            record, = current
        service._access.authorize_read(record, actor=str(actor or ""))
        read.indexed = record
        return record


def with_collaboration_descriptors(
    service: "ResourceService",
    records: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    return service._collaboration_descriptors(records)


def collaboration_descriptors(
    service: "ResourceService",
    records: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    items = list(records)
    attributes = service._collaboration.attributes_for_records(
        record
        for record in items
        if record.get("resource_type") in COLLABORATION_RESOURCE_TYPES
    )
    missing = [(r["resource_type"], r["resource_id"]) for r in items
               if r.get("resource_type") in COLLABORATION_RESOURCE_TYPES and r["resource_id"] not in attributes]
    retired = deleted_resource_keys(missing)
    return [
        {**record, "attributes": attributes[record["resource_id"]]}
        if record["resource_id"] in attributes else record
        for record in items
        if (record.get("resource_type"), record["resource_id"]) not in retired
        and (record.get("resource_type") != "workspace" or record["resource_id"] in attributes)
    ]


def warm(service: "ResourceService") -> None:
    try:
        index = service._index()
    except RuntimeError:
        # A service built without an index (test servers, tools) has
        # nothing more to load.
        return
    deadline = time.monotonic() + 360
    while True:
        try:
            index.query(actor="", limit=1)
            return
        except ResourceServiceUnavailable:
            if time.monotonic() >= deadline:
                return
            time.sleep(2)


def route_change(service: "ResourceService", item: ResourceChange) -> list[str]:
    mark = time.perf_counter()
    try:
        return service._route_change_untimed(item)
    finally:
        lap("notify.route", mark)


def route_change_untimed(service: "ResourceService", item: ResourceChange) -> list[str]:
    mark = time.perf_counter()
    index = service._index()
    detected_type = item.resource_type
    if item.resource_id and detected_type:
        service._identity.validate(item.resource_id, detected_type)
    elif item.resource_id:
        detected_type = service._identity.parse(item.resource_id).resource_type
    if detected_type:
        if not service._identity.is_registered(detected_type):
            raise ValueError(f"unregistered resource type: {detected_type}")
    lap("notify.route.identity", mark)
    return index.change_targets(
        path=item.path,
        resource_id=item.resource_id,
        resource_type=detected_type,
    )


def enqueue_change(
    service: "ResourceService",
    targets: tuple[str, ...],
    item: ResourceChange,
) -> list[str]:
    mark = time.perf_counter()
    try:
        return service._index().queue_change(
            targets,
            path=item.path,
        )
    finally:
        lap("notify.enqueue", mark)


def notify_source_changed(
    service: "ResourceService",
    *,
    path: str = "",
    resource_id: str = "",
    resource_type: str = "",
    kind: str = "unknown",
    wait: bool = False,
    timeout: float = 90.0,
) -> dict[str, object]:
    change = ResourceChange(
        kind=kind,
        path=path,
        resource_id=resource_id,
        resource_type=resource_type,
    )
    notification = service._changes.notify(change)
    result = notification.as_dict()
    if not wait:
        return result
    finished = (
        service._index().wait_for_refresh(
            notification.targets,
            timeout=max(0.0, float(timeout)),
        )
        if notification.targets
        else True
    )
    return {
        **result,
        "waited": True,
        "finished": bool(finished),
    }
