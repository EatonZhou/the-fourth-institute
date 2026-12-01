"""Browser-bound administrative instructions and their domain owners."""
from functools import partial, wraps
import logging

from management_common.feature_contributions import contribution
from management_common.instance import areas, manifest
from management_common import instance_control_jobs
from management_common.portal import network
from management_portal import permission_system
from management_portal.hatg.contracts import InstructionError, invalid, not_found
from management_portal.resources.project_registry import KNOWLEDGE_TAGS_ID
from management_portal.society_service.shared import portal_feature_switches

from . import web_accounts


_DIRECTORY_OPERATIONS = frozenset({"BrowseProviderAccountDirectories", "DiscoverProviderAccountDirectories"})


def authorize(declaration, arguments, context, *, instruction_id=""):
    if declaration.name not in HANDLERS:
        return permission_system.authorize_instruction(
            declaration, arguments, context, instruction_id=instruction_id,
        )
    actor = context.caller
    if declaration.name in _DIRECTORY_OPERATIONS:
        if not permission_system.allows(actor, "RegisterProviderAccount", {}):
            raise InstructionError("instruction.forbidden", "没有新增执行账号的权限。")
    elif declaration.name == "GetKnowledgeTagsBinding":
        if not permission_system.allows_roles(actor, [("@viewer", "@shared")]):
            raise InstructionError("instruction.forbidden", "当前身份没有读取知识标签的权限")
    else:
        is_admin = web_accounts._PORTAL_ACCESS.user(actor).get("category") == "portal_admin"
        delegated_user_management = (
            not is_admin and declaration.name == "GetPortalAccessControl"
            and permission_system.allows(actor, "CreateUser", {})
        )
        if not is_admin and not delegated_user_management:
            raise InstructionError("instruction.forbidden", "Portal administrator account required")


def _result(handler=None, *, unavailable=False, failure_message=None, bad_input=False, invalid_message=None, paged=False):
    if handler is None:
        return partial(_result, unavailable=unavailable, failure_message=failure_message,
                       bad_input=bad_input, invalid_message=invalid_message, paged=paged)

    @wraps(handler)
    def execute(inv):
        try:
            value = handler(inv)
            result = {"administration": value}
            if paged and value.get("next_cursor"):
                result["next_cursor"] = value["next_cursor"]
            return result
        except InstructionError:
            raise
        except PermissionError as exc:
            raise InstructionError("instruction.forbidden", str(exc)) from None
        except network.ProxyConflict as exc:
            raise InstructionError("instruction.version_conflict", str(exc)) from None
        except Exception as exc:
            if isinstance(exc, ValueError) and (bad_input or invalid_message):
                raise invalid(invalid_message or str(exc)) from None
            if failure_message:
                logging.warning("%s failed: %s", inv.name, type(exc).__name__)
            code = "instruction.owner_unavailable" if unavailable else "instruction.failed"
            raise InstructionError(code, failure_message or str(exc)) from None

    return execute


@_result(unavailable=True)
def list_instances(inv):
    return instance_control_jobs.command("list", current=str(manifest.load().root))


@_result(unavailable=True, bad_input=True)
def submit_instance_action(inv):
    return instance_control_jobs.command(inv.argument("action"), name=inv.argument("name"))


@_result(failure_message="无法读取网络设置")
def read_network(inv):
    return network.read_settings()


@_result(failure_message="无法保存代理设置，请重试",
         invalid_message="代理设置无效，请检查代理地址和字段后重试")
def write_network(inv):
    return network.update_proxy(inv.argument("proxy"), expected_revision=inv.argument("expected_revision"))


@_result
def read_paths(inv):
    return areas.area_report(manifest.load(), measure=False)


@_result
def measure_path(inv):
    name = inv.argument("name")
    instance = manifest.load()
    if name in manifest.AREAS:
        path = instance.area(name)
    elif name in manifest.FIXED_DIRECTORIES:
        path = instance.directory(name)
    else:
        raise invalid("Unknown data directory")
    return {"name": name, "size": areas.directory_size(path)}


@_result(unavailable=True, bad_input=True)
def move_area(inv):
    return instance_control_jobs.submit_area_move(manifest.load().name, inv.argument("area"), inv.argument("target"))


@_result(unavailable=True)
def instance_operation(inv):
    return {"operation": instance_control_jobs.operation(manifest.load().root)}


def _scheduling(name):
    action = contribution(name)
    if action is None:
        raise not_found("WALL scheduling is unavailable")
    return action


@_result(unavailable=True, failure_message="无法读取 WALL 定时任务状态")
def wall_status(inv):
    return _scheduling("web.wall_scheduling_status")()


@_result(unavailable=True, failure_message="无法保存 WALL 定时任务状态", bad_input=True)
def wall_enabled(inv):
    return _scheduling("web.wall_set_scheduling_enabled")(inv.argument("enabled"))


@_result(unavailable=True, bad_input=True)
def feature_status(inv):
    return portal_feature_switches.status(inv.argument("name"), inv.caller)


@_result(unavailable=True, bad_input=True)
def feature_enabled(inv):
    return portal_feature_switches.set_enabled(inv.argument("name"), inv.argument("enabled"), inv.caller)


@_result(failure_message="Unable to load access control.")
def access_control(inv):
    return web_accounts._admin_access_payload(inv.caller)


@_result(bad_input=True)
def discover_directories(inv):
    from .http_account_directories import discover
    return discover(inv.argument("provider"))


@_result(bad_input=True, paged=True)
def browse_directories(inv):
    from management_portal.execution.accounts.directory_discovery import browse
    return browse(inv.argument("path"), cursor=inv.argument("cursor") or "", limit=inv.argument("limit"))


@_result
def tags_binding(inv):
    return {"resource_id": KNOWLEDGE_TAGS_ID,
            "can_update": permission_system.allows_roles(inv.caller, [("@admin", "@shared")])}


HANDLERS = {
    "ListPortalInstances": list_instances,
    "SubmitPortalInstanceAction": submit_instance_action,
    "GetPortalNetworkSettings": read_network,
    "UpdatePortalNetworkProxy": write_network,
    "GetPortalDataDirectories": read_paths,
    "MeasurePortalDataDirectory": measure_path,
    "SubmitPortalDataAreaMove": move_area,
    "GetPortalInstanceOperation": instance_operation,
    "GetPortalWallScheduling": wall_status,
    "SetPortalWallScheduling": wall_enabled,
    "GetPortalFeatureSwitch": feature_status,
    "SetPortalFeatureSwitch": feature_enabled,
    "GetPortalAccessControl": access_control,
    "DiscoverProviderAccountDirectories": discover_directories,
    "BrowseProviderAccountDirectories": browse_directories,
    "GetKnowledgeTagsBinding": tags_binding,
}
