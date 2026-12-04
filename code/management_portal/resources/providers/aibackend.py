"""AI backend resources: address resolution, content and index projection."""
from __future__ import annotations

import json

from .. import aibackend_store

# What anyone who can resolve the backend may read: no directory, secret path or login material.
_PUBLIC = ("resource_id", "resource_type", "key", "title", "grantees", "created_by", "created_for",
           "version", "created_at", "updated_at")


def _public(record):
    return {key: record[key] for key in _PUBLIC if key in record}


def install_resolver(service):
    def resolve(address, **_context):
        if "/" in address:
            raise KeyError(address)
        record = _public(aibackend_store.get(address))
        return {"address": address, "root_id": address, "resource_type": "aibackend", "target_kind": "aibackend",
                "record": record, "detail": record, "exists": True, "content_kind": "json",
                "filename": address + ".json"}

    def read(resolved, **_context):
        current = resolve(resolved["address"])
        return json.dumps(current["detail"], ensure_ascii=False).encode(), "application/json", current

    service.register_resolver("aibackend", resolve, read_content=read)


class AibackendRegistryProjection:
    projection_version = "1"
    resource_type = aibackend_store.RESOURCE_TYPE
    collection = aibackend_store.COLLECTION

    def validate(self, resource_id, raw):
        from management_common.resource.identity import get_resource_type_registry

        get_resource_type_registry().validate(resource_id, self.resource_type)
        if raw.get("resource_id") != resource_id or raw.get("resource_type") != self.resource_type:
            raise ValueError("AI backend registry identity mismatch")
        return raw

    def project(self, item, *, adapter):
        from management_portal.resources.resource_index_records import resource_record

        kind, _, name = str(item.get("key") or "").partition(":")
        # The permission facts of a backend are read back from these attributes.
        attributes = {"key": item.get("key", ""), "backend_kind": kind, "version": item["version"],
                      **{key: item[key] for key in ("created_by", "created_for", "grantees") if key in item}}
        return resource_record(resource_id=item["resource_id"], resource_type=self.resource_type,
                               title=item.get("title") or name, summary="AI 接入", adapter=adapter,
                               modified_at=item["updated_at"], attributes=attributes, facets=["aibackend", kind],
                               search_terms=[name])
