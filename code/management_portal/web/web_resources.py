"""What Web routes ask the resource system: index change hints, Portal locations and
reference payloads of addresses, the existence check of page routes and the
readable part of a knowledge graph.
"""
from __future__ import annotations
import logging

import json
import sys
from urllib.parse import unquote

from management_portal.web.views import conversation_index_projection
from management_portal.resources import get_resource_service, ResourceService
from management_portal.resources.portal import canonical_portal_location
from management_portal.society_service import SocietyServiceUnavailable


def _notify_resource_index(
    *,
    path: str = "",
    resource_id: str = "",
    resource_type: str = "",
    kind: str = "unknown",
    wait: bool = False,
    timeout: float = 60.0,
) -> dict[str, object]:
    try:
        return get_resource_service().notify_source_changed(
            path=path,
            resource_id=resource_id,
            resource_type=resource_type,
            kind=kind,
            wait=wait,
            timeout=timeout,
        )
    except Exception as exc:
        # Source writes remain authoritative even when an optional index hint
        # cannot be queued. Low-frequency reconciliation will recover it.
        print(
            json.dumps(
                {
                    "event": "resource_change_notification_failed",
                    "path": path,
                    "resource_id": resource_id,
                    "resource_type": resource_type,
                    "kind": kind,
                    "error": str(exc),
                },
                ensure_ascii=False,
            ),
            file=sys.stderr,
            flush=True,
        )
        return {"accepted": False, "error": str(exc)}


def _resource_portal_location(address: object, actor: object = "") -> str:
    clean_address = unquote(str(address or "")).strip().strip("/")
    if not clean_address:
        return ""
    fallback = (
        ResourceService.portal_url_for_address(clean_address)
        if "/" not in clean_address else ""
    )
    try:
        reference = get_resource_service().reference(
            clean_address,
            actor=str(actor or ""),
        )
    except (KeyError, FileNotFoundError, PermissionError, RuntimeError, ValueError):
        return fallback
    return canonical_portal_location(clean_address, reference.get("url")) or fallback


def resource_reference_rows(addresses, actor):
    from management_portal.resources.reference_batch import MAX_ADDRESSES

    if not isinstance(addresses, list):
        raise ValueError("addresses must be an array")
    if not addresses:
        return []
    service = get_resource_service()
    rows = []
    for start in range(0, len(addresses), MAX_ADDRESSES):
        batch = addresses[start:start + MAX_ADDRESSES]
        rows.extend(service.references(batch, actor=actor)["items"])
    residents = {}
    for row in rows:
        ref = row.get("reference") or {}
        if ref.get("resource_type") == "resident" and ref.get("resource_id"):
            residents.setdefault(ref["resource_id"], []).append(row)
    if residents:
        try:
            urls = conversation_index_projection.resident_navigation_urls(list(residents), actor)
        except SocietyServiceUnavailable:
            urls = dict.fromkeys(residents)
        except (KeyError, PermissionError, RuntimeError, ValueError):
            urls = {}
        except Exception as error:
            logging.getLogger(__name__).warning("resource_reference_rows failed (%s)", type(error).__name__)
            urls = dict.fromkeys(residents)
        for resident_id, url in urls.items():
            for row in residents[resident_id]:
                if url is None:
                    row.clear()
                    row["status"] = "unavailable"
                else:
                    row["reference"]["url"] = url
    return rows


def _resource_reference_payload(address: str, actor: str) -> dict:
    reference = dict(get_resource_service().reference(address, actor=actor))
    if str(reference.get("resource_type") or "").strip() != "resident":
        return reference
    resident_id = str(reference.get("resource_id") or "").strip()
    if not resident_id:
        return reference
    try:
        navigation = conversation_index_projection.get_resident_navigation(
            resident_id,
            actor=actor,
        )
    except SocietyServiceUnavailable:
        raise
    except (KeyError, PermissionError, RuntimeError, ValueError):
        return reference
    navigation_url = (
        str(navigation.get("url") or "").strip()
        if isinstance(navigation, dict)
        else ""
    )
    if navigation_url:
        reference["url"] = navigation_url
    return reference


# Page routes check only who calls and that the named resource exists;
# permissions belong to the permission system (decision_b820faf42218).
def _require_resource(resource_id: str, actor: str) -> dict:
    if not str(actor or "").strip():
        raise PermissionError("需要登录")
    return get_resource_service().get(resource_id, actor=actor)


def _filter_resource_graph(payload: dict, actor: str) -> dict:
    from management_portal.resources.resource_views import filter_resource_graph

    return filter_resource_graph(payload, actor, get_resource_service())
