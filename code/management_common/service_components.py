"""Portal service declarations, independent of instance and platform policy.

Instance manifests select installed components and external service programs.
All built-in inventory views below derive from the same declarations.
"""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class MigrationTrigger:
    name: str
    paths: tuple[str, ...]


@dataclass(frozen=True)
class ServiceComponent:
    name: str
    module: str = ''
    aliases: tuple[str, ...] = ()
    dependencies: tuple[str, ...] | None = None
    core: bool = False
    shared: bool = False
    client_dependency: bool = False
    build_identity: bool = False
    rpc: bool = False
    functional: bool = False
    restart_label: str = ''
    restart_order: int = 0
    default_restart: bool = True
    ordered: bool = True
    account: bool = False
    migrations: tuple[MigrationTrigger, ...] = ()


COMPONENT_DECLARATIONS = (
    ServiceComponent('postgres', dependencies=(), core=True, client_dependency=True),
    ServiceComponent('nats', dependencies=(), core=True, client_dependency=True),
    ServiceComponent('resource', 'management_portal.resources.server',
                     dependencies=('postgres', 'nats'), core=True, shared=True, client_dependency=True,
                     build_identity=True, rpc=True, restart_label='resource', restart_order=1,
                     migrations=(MigrationTrigger('tools', ('management_portal/resources/tool_migration.py', 'management_portal/society_service/resident_tool_default_migration.py', 'management_portal/society_service/resident_tool_defaults.py', 'management_portal/society_service/tool_selection_migration.py', 'scripts/migrate_builtin_tools.py', 'scripts/migrate_resident_tool_defaults.py')),)),
    ServiceComponent('execution', 'management_portal.execution.service',
                     dependencies=('postgres', 'nats', 'resource'), core=True, shared=True, client_dependency=True,
                     build_identity=True, rpc=True, restart_label='execution-service', restart_order=2),
    ServiceComponent('society', 'management_portal.society_service.server',
                     dependencies=('postgres', 'nats', 'resource', 'execution'), core=True, shared=True, client_dependency=True,
                     build_identity=True, rpc=True, restart_label='lineage', restart_order=4,
                     migrations=(MigrationTrigger('isa_names', ('management_portal/hatg/instruction_renames.py', 'management_portal/permission_system/scheme/d066_migration.py', 'management_portal/permission_system/scheme/repository.py', 'management_portal/society_service/facade_members.py', 'management_portal/society_service/instruction_name_migration.py', 'management_portal/society_service/instruction_normalization.py', 'management_portal/society_service/isa_contract_migration.py', 'management_portal/society_service/isa_definition_normalization.py', 'management_portal/society_service/server.py')),)),
    ServiceComponent('worker', 'management_portal.execution.worker_manager', core=True, shared=True,
                     build_identity=True, restart_label='execution-worker', restart_order=3, default_restart=False),
    ServiceComponent('claude-code', 'management_portal.claude_code_daemon', aliases=('claude',)),
    ServiceComponent('kimi-code', 'management_portal.kimi_code_server', aliases=('kimi',)),
    ServiceComponent('dev-web'),
    ServiceComponent('web', core=True, build_identity=True, rpc=True, restart_label='web'),
    ServiceComponent('gateway', 'management_portal.portal_deployment_router', dependencies=('web', 'dev-web')),
    ServiceComponent('ai-socket-relay', 'management_portal.ai_socket_relay', ordered=False),
    ServiceComponent('telepus-telegram-router', 'management_portal.telepus.router_service', functional=True, ordered=False),
    ServiceComponent('telepus-portal-refresh', 'management_portal.telepus.refresh_service', functional=True, ordered=False),
    ServiceComponent('telepus-weixin-router', 'management_portal.telepus.weixin_service', functional=True, ordered=False),
    ServiceComponent('codex-app-server', account=True, ordered=False),
    ServiceComponent('kimi-account', dependencies=('postgres',), account=True, ordered=False),
    ServiceComponent('antigravity-account', dependencies=('postgres',), account=True, ordered=False),
    ServiceComponent('claude-account', account=True, ordered=False),
)
COMPONENTS = {name: item for item in COMPONENT_DECLARATIONS for name in (item.name, *item.aliases)}
ORDER = tuple(name for name, item in COMPONENTS.items() if item.ordered)
SHARED = tuple(item.name for item in COMPONENT_DECLARATIONS if item.shared)
CORE_COMPONENTS = tuple(item.name for item in COMPONENT_DECLARATIONS if item.core)
BUILD_IDENTITY_COMPONENTS = frozenset(item.name for item in COMPONENT_DECLARATIONS if item.build_identity)
MODULES = {name: item.module for name, item in COMPONENTS.items() if item.module}
FUNCTIONAL_MODULES = {name: item.module for name, item in COMPONENTS.items() if item.functional}
RPC_SOCKET_NAMES = frozenset(f'{item.name}-service.sock' for item in COMPONENT_DECLARATIONS if item.rpc)
_RESTART = sorted((item for item in COMPONENT_DECLARATIONS if item.restart_label), key=lambda item: item.restart_order)
RESTART_TARGETS = {item.restart_label: item.name for item in _RESTART}
RESTART_COMPONENTS = tuple(RESTART_TARGETS)
DEFAULT_RESTART_COMPONENTS = tuple(item.restart_label for item in _RESTART if item.default_restart)
_CLIENT_DEPENDENCIES = tuple(item.name for item in COMPONENT_DECLARATIONS if item.client_dependency)


def declaration(component: str) -> ServiceComponent | None:
    name, separator, account = component.partition('@')
    item = COMPONENTS.get(name)
    if item is None or item.account != bool(separator):
        return None
    if separator and not re.fullmatch(r'[A-Za-z0-9_-]+', account):
        return None
    return item


def is_builtin(component: str) -> bool:
    return declaration(component) is not None


def component_dependencies(component: str) -> tuple[str, ...]:
    item = declaration(component)
    return item.dependencies if item is not None and item.dependencies is not None else _CLIENT_DEPENDENCIES


def migration_names(paths, components, *, initial=False) -> frozenset[str]:
    """Persistent cutovers are component contracts, separate from process imports."""
    changed = {str(path).removeprefix("code/") for path in paths}
    return frozenset(trigger.name for component in components
                     if (item := declaration(component)) is not None
                     for trigger in item.migrations
                     if initial or changed.intersection(trigger.paths))
