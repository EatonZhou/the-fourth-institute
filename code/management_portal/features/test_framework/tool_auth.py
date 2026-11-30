"""Authenticate Test Tool callers through the existing page domain."""
from management_common.principal.principal_core import actor_principal
from management_portal.web import page_api_auth


def authorized_actor(inv):
    principal = actor_principal(inv.caller)
    try:
        return page_api_auth.authorize({
            "type": {"user": "user", "resident": "agent"}.get(principal.kind),
            "id": principal.id,
            "lineage_id": inv.argument("lineage_id"),
        })
    except PermissionError:
        raise
    except Exception as exc:
        from management_portal.hatg.contracts import InstructionError
        raise InstructionError("instruction.owner_unavailable", "Test API 身份校验暂不可用") from exc
