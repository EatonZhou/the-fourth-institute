"""The domain service clients Portal Web calls: SocietyService and ExecutionService."""
from __future__ import annotations

from management_portal.execution import get_execution_service
from management_portal.society_service import get_society_service


_SOCIETY_SERVICE = get_society_service()
resident_api = _SOCIETY_SERVICE.resident
workspace_api = _SOCIETY_SERVICE.workspace
lineage_domain = _SOCIETY_SERVICE.lineage
execution_api = get_execution_service()


def runtime_catalog(actor, *, resident_id="", backend="", account_id="", include_backends=False):
    """Only an automatic destination is scoped across a Resident's subscription accounts."""
    from management_portal.execution.accounts.backends import offered

    if resident_id and backend and not account_id and not include_backends:
        return resident_api.get_resident_automatic_catalog(resident_id, actor, backend)
    route = resident_api.get_resident_runtime_route(resident_id, actor) if resident_id else {}
    return offered(resident_id or actor, execution_api.runtime_catalog(
        account_id=route.get("account_id") or account_id,
        backend=route.get("backend") or backend,
        include_backends=include_backends,
    ))
