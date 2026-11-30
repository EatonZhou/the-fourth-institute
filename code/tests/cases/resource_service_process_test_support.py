"""Shared test fixtures for resource service process."""

from __future__ import annotations
from management_portal.resources.service import ResourceService


class FakePublisher:
    def health(self):
        return {"connected": False}

    def publish(self, _subject, _payload):
        return True


class FakeResourceService(ResourceService):
    # Inherit the current named-operation surface. Only the protocol owners
    # exercised below are replaced, with no production service initialization.
    def __init__(self):
        pass

    def status(self):
        return {
            "schema": "tfi.resource-index.v3",
            "resource_count": 1,
        }

    def query(self, **params):
        return {
            "actor": params.get("actor", ""),
            "resources": [
                {
                    "resource_id": "paper_0123456789ab",
                    "resource_type": "paper",
                    "title": "Test paper",
                }
            ],
        }

    def suggest(self, **params):
        return {
            "actor": params.get("actor", ""),
            "query": params.get("q", ""),
            "resource_type": params.get("resource_type", ""),
            "resources": [{
                "resource_id": "resident_c74705728adf",
                "resource_type": "resident",
                "title": "代码整理",
                "url": "/lineage?resident=resident_c74705728adf",
            }],
        }

    def open_content(self, address, *, actor="", max_bytes=4 * 1024 * 1024):
        assert actor == "alice"
        if address.endswith("/file/large.pdf"):
            return {"address": address, "target_kind": "file", "content_size": 10, "content_mtime_ns": 1}
        return b"body", "text/plain", {"address": address}


    def register(self, _resource_type, payload, **_kwargs):
        if payload.get("missing"):
            raise FileNotFoundError("experiment workspace missing")
        raise PermissionError("Project contributor permission required")

    def sync_collaboration_resources(self, resources, *, domain_identity=""):
        assert domain_identity == "society-service"
        return {
            "schema": "tfi.collaboration-sync-result.v1",
            "resources": [
                {"resource_id": item["descriptor"]["resource_id"]}
                for item in resources
            ],
        }
