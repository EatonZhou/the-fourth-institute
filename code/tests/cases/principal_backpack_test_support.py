"""Shared test fixtures for principal backpack."""

from __future__ import annotations
import copy
from management_portal.resources.contracts import ResourceQuery


RESIDENT = "resident_0123456789ab"


class Access:
    records = {
        "admin": {"username": "admin", "status": "active", "category": "portal_admin"},
        "alice": {"username": "alice", "status": "active", "category": "member", "email": "private@example.test"},
        "bob": {"username": "bob", "status": "active", "category": "member"},
    }

    def user(self, principal):
        return copy.deepcopy(self.records[principal])

    def list_users(self, names=()):
        return copy.deepcopy(list(self.records.values()))

    def is_active(self, principal):
        return principal in self.records

    def is_portal_admin(self, principal):
        return principal == "admin"


class Resources:
    def __init__(self):
        self.calls = []

    def query(self, **kwargs):
        self.calls.append(kwargs)
        query = ResourceQuery.from_kwargs(kwargs)
        return {"resources": [{"resource_id": RESIDENT, "resource_type": "resident", "title": "Researcher", "attributes": {"status": "active", "secret": "never-render"}}], "total": 120, "has_more": query.offset + query.limit < 120}

    def get(self, identifier, *, actor):
        self.calls.append((identifier, actor))
        if identifier != RESIDENT:
            raise KeyError(identifier)
        return {"resource_id": RESIDENT, "resource_type": "resident", "title": "Researcher", "status": "active", "project_ids": ["P"], "relations": [{"kind": "workspace", "target_id": "workspace_0123456789ab"}], "attributes": {"secret": "never-render"}}
