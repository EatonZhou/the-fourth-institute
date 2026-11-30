"""Portal service declarations, independent of instance and platform policy.

Instance manifests select installed components and external service programs.
All built-in inventory views below derive from the same declarations.
"""
from dataclasses import dataclass
from pathlib import Path
import re

from management_common.distribution.feature_manifest import installed_features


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


_CORE_DECLARATIONS = (
    ServiceComponent('postgres', dependencies=(), core=True, client_dependency=True),
    ServiceComponent('nats', dependencies=(), core=True, client_dependency=True),
    ServiceComponent('resource', 'management_portal.resources.server',
                     dependencies=('postgres', 'nats'), core=True, shared=True, client_dependency=True,
                     build_identity=True, rpc=True, restart_label='resource', restart_order=1),
    ServiceComponent('execution', 'management_portal.execution.service',
                     dependencies=('postgres', 'nats', 'resource'), core=True, shared=True, client_dependency=True,
                     build_identity=True, rpc=True, restart_label='execution-service', restart_order=2),
    ServiceComponent('society', 'management_portal.society_service.server',
                     dependencies=('postgres', 'nats', 'resource', 'execution'), core=True, shared=True, client_dependency=True,
                     build_identity=True, rpc=True, restart_label='lineage', restart_order=4),
    ServiceComponent('worker', 'management_portal.execution.worker_manager', core=True, shared=True,
                     build_identity=True, restart_label='execution-worker', restart_order=3, default_restart=False),
    ServiceComponent('claude-code', 'management_portal.execution.providers.claude_code_daemon', aliases=('claude',)),
    ServiceComponent('kimi-code', 'management_portal.execution.providers.kimi_code_server', aliases=('kimi',)),
    ServiceComponent('dev-web'),
    ServiceComponent('web', core=True, build_identity=True, rpc=True, restart_label='web'),
    ServiceComponent('gateway', 'management_portal.runtime.portal_deployment_router', dependencies=('web', 'dev-web')),
    ServiceComponent('ai-socket-relay', 'management_portal.execution.providers.ai_socket_relay', ordered=False),
    ServiceComponent('codex-app-server', account=True, ordered=False),
    ServiceComponent('kimi-account', dependencies=('postgres',), account=True, ordered=False),
    ServiceComponent('antigravity-account', dependencies=('postgres',), account=True, ordered=False),
    ServiceComponent('claude-account', account=True, ordered=False),
)

def feature_components(root: Path, reserved: set[str]):
    """Build the service inventory from the packages present in this installation."""
    names = set(reserved)
    for feature in installed_features(root):
        for name, spec in feature.services.items():
            module = spec['module']
            if name in names or not re.fullmatch(r'[a-z][a-z0-9-]*', name):
                raise ValueError(f'{feature.key}: duplicate or invalid service name {name!r}')
            prefix = f'management_portal.features.{feature.key}.'
            if not module.startswith(prefix) or not all(part.isidentifier() for part in module.split('.')):
                raise ValueError(f'{name}: invalid feature service module {module!r}')
            dependencies = tuple(spec['dependencies'])
            names.add(name)
            yield ServiceComponent(name, module, dependencies=dependencies, functional=True, ordered=False)


_FEATURE_ROOT = Path(__file__).resolve().parents[2] / 'management_portal' / 'features'
_RESERVED_NAMES = {name for item in _CORE_DECLARATIONS for name in (item.name, *item.aliases)}
COMPONENT_DECLARATIONS = (*_CORE_DECLARATIONS, *feature_components(_FEATURE_ROOT, _RESERVED_NAMES))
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
