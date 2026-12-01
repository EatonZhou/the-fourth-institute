from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from management_common.principal.principal_core import is_user_or_resident
from management_portal.permission_system.access.file_access_policy import require_identity


_batch_read_access = ContextVar("resource_batch_read_access", default=None)


class ResourceAccessPolicy:
    """Resource discovery and direct reads ask the active permission scheme.

    Lists use the same ResolveResource requirement as an exact identity read,
    in a batch before pagination. Domain resolvers retain their business rules.
    """

    def readable_ids(self, identifiers, *, actor: str = "") -> set[str]:
        from management_portal import permission_system

        if not is_user_or_resident(actor):
            return set()
        return permission_system.permitted_ids(actor, "ResolveResource", "address", identifiers)

    @contextmanager
    def reference_batch(self, identifiers, *, actor):
        roots = frozenset(identifiers)
        allowed = self.readable_ids(roots, actor=actor)
        token = _batch_read_access.set((self, actor, roots, allowed))
        try:
            yield
        finally:
            _batch_read_access.reset(token)

    def can_read(self, value: Mapping[str, Any], *, actor: str = "") -> bool:
        identifier = str(value.get("resource_id") or value.get("root_id") or "")
        batch = _batch_read_access.get()
        if batch and batch[0] is self and batch[1] == actor and identifier in batch[2]:
            return identifier in batch[3]
        return bool(identifier) and identifier in self.readable_ids([identifier], actor=actor)

    def authorize_read(self, value: Mapping[str, Any], *, actor: str = "") -> None:
        if not self.can_read(value, actor=actor):
            raise PermissionError("Resource is not accessible to this authenticated actor")
