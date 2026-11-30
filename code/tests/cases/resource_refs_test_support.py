"""Shared test fixtures for resource refs."""

from __future__ import annotations


class _FakeResourceService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def parse_address(self, address: str):
        if address.startswith("unknown_"):
            raise ValueError("unregistered resource type")
        return type("Parsed", (), {"value": address})()

    def reference(self, address: str, *, actor: str = "") -> dict:
        self.calls.append((address, actor))
        if address.startswith("repo_ffffffffffff"):
            raise PermissionError("forbidden")
        root_id = address.partition("/")[0]
        return {
            "address": address,
            "resource_id": root_id,
            "resource_type": root_id.rpartition("_")[0],
            "title": "Resolved resource",
            "summary": "Resolver metadata",
            "status": "resolved",
            "url": f"/r/{address}",
        }
