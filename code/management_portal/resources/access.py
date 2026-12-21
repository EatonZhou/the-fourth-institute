from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from management_common.principal.principal_core import is_user_or_resident
from management_portal.permission_system.access.file_access_policy import require_identity as require_identity


_batch_read_access = ContextVar("resource_batch_read_access", default=None)


@dataclass
class _RootRead:
    service: Any
    actor: str
    root: str
    allowed: bool | None = None
    indexed: dict | None = None


_root_read = ContextVar("resource_root_read", default=None)


def current_indexed_record(service, actor, root):
    """The already authorized row for a projection within this exact root read."""
    current = _root_read.get()
    if (current is not None and current.service is service and current.actor == actor
            and current.root == root and current.allowed is True
            and type(service._access) is ResourceAccessPolicy):
        return current.indexed
    return None


@contextmanager
def root_read(service, actor, root):
    """Share only the ResolveResource decision and index row of this one root read."""
    current = _root_read.get()
    if current and current.service is service and current.actor == actor and current.root == root:
        yield current
        return
    current = _RootRead(service, actor, root)
    token = _root_read.set(current)
    try:
        yield current
    finally:
        _root_read.reset(token)
        # A copied execution context must not retain an authorization or row.
        current.service = current.indexed = current.allowed = None


class ResourceAccessPolicy:
    """Resource discovery and direct reads ask the active permission scheme.

    Lists use the same ResolveResource requirement as an exact identity read,
    in a batch before pagination. Domain resolvers retain their business rules.
    """

    def readable_ids(self, identifiers, *, actor: str = "") -> set[str]:
        from management_portal import permission_system

        if not is_user_or_resident(actor):
            return set()
        ids = list(dict.fromkeys(identifiers))
        if not ids:
            return set()
        current = _root_read.get()
        # The index creates a default policy of its own. Custom policies must
        # still make their own checks. A multi-root query never borrows a result.
        if (current and current.service is not None and current.actor == actor and ids == [current.root]
                and type(self) is ResourceAccessPolicy and type(current.service._access) is ResourceAccessPolicy):
            if current.allowed is None:
                batch = _batch_read_access.get()
                if batch and batch[0] is current.service._access and batch[1] == actor and current.root in batch[2]:
                    current.allowed = current.root in batch[3]
                else:
                    current.allowed = current.root in permission_system.permitted_ids(
                        actor, "ResolveResource", "address", ids)
            return {current.root} if current.allowed else set()
        return permission_system.permitted_ids(actor, "ResolveResource", "address", ids)

    @contextmanager
    def reference_batch(self, identifiers, *, actor):
        roots = set(identifiers)
        allowed = set(self.readable_ids(roots, actor=actor))
        token = _batch_read_access.set((self, actor, roots, allowed))
        try:
            yield
        finally:
            _batch_read_access.reset(token)
            roots.clear()
            allowed.clear()

    def can_read(self, value: Mapping[str, Any], *, actor: str = "") -> bool:
        identifier = str(value.get("resource_id") or value.get("root_id") or "")
        batch = _batch_read_access.get()
        if batch and batch[0] is self and batch[1] == actor and identifier in batch[2]:
            return identifier in batch[3]
        return bool(identifier) and identifier in self.readable_ids([identifier], actor=actor)

    def authorize_read(self, value: Mapping[str, Any], *, actor: str = "") -> None:
        if not self.can_read(value, actor=actor):
            raise PermissionError("Resource is not accessible to this authenticated actor")
