"""Web-owned read surface for the authenticated backup page."""
from management_common.principal.principal_core import actor_principal
from management_portal.hatg.contracts import InstructionError


def get_resource_backup_overview(inv):
    if actor_principal(inv.caller).kind != "user":
        raise InstructionError("instruction.forbidden", "备份页历史概览仅向登录用户提供")
    from .backend import get_overview

    return {"overview": get_overview(inv.caller)}


HANDLERS = {"GetResourceBackupOverview": get_resource_backup_overview}
