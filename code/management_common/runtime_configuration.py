"""Process configuration projected from the instance and the launcher.

Environment is a bootstrap transport, not a set of independent mode/path
overrides. Secret contents remain with their owners. Tests bind an explicit
configuration; they do not add production environment switches.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import os
from pathlib import Path
from typing import Iterator

from .instance.manifest import InstanceManifest, current_instance


# Existing non-secret process options. There is one default for each name.
_OPTION_DEFAULTS = {'PORTAL_ALLOWED_USERS': '',
 'PORTAL_CHAT_ATTACHMENT_RETENTION_DAYS': '30',
 'PORTAL_CLAUDE_CODE_IDLE_SECONDS': '3600',
 'PORTAL_CLAUDE_CODE_MAX_LOADED_SESSIONS': '24',
 'PORTAL_CLAUDE_CODE_PROVIDER_PROFILE': '',
 'PORTAL_CODEX_APP_SERVER_IDLE_UNSUBSCRIBE_SECONDS': '18000',
 'PORTAL_CODEX_APP_SERVER_MAX_LOADED_THREADS': '30',
 'PORTAL_CODEX_DEFAULT_MODEL': 'gpt-6.3-astra',
 'PORTAL_CODEX_DEFAULT_REASONING_EFFORT': 'high',
 'PORTAL_EXECUTION_DISPATCH_INTERVAL_MAX_SECONDS': '6',
 'PORTAL_EXECUTION_DISPATCH_INTERVAL_MIN_SECONDS': '2',
 'PORTAL_EXECUTION_MAX_CONCURRENCY': '8',
 'PORTAL_EXECUTION_WORKER_DRAIN_TIMEOUT_SECONDS': '180',
 'PORTAL_EXECUTION_WORKER_FAILURE_LOG_INTERVAL_SECONDS': '300',
 'PORTAL_EXECUTION_WORKER_FATAL_MODE': None,
 'PORTAL_EXECUTION_WORKER_HEALTH_PATH': None,
 'PORTAL_EXECUTION_WORKER_ID': None,
 'PORTAL_EXECUTION_WORKER_INITIAL_STATE': 'active',
 'PORTAL_EXECUTION_WORKER_KILL_GRACE_SECONDS': '30',
 'PORTAL_EXECUTION_WORKER_PARALLELISM': '0',
 'PORTAL_EXECUTION_WORKER_READY_TIMEOUT': '90',
 'PORTAL_EXECUTION_WORKER_RETRY_INITIAL_SECONDS': '5',
 'PORTAL_EXECUTION_WORKER_RETRY_JITTER': '0.2',
 'PORTAL_EXECUTION_WORKER_RETRY_MAX_SECONDS': '300',
 'PORTAL_EXECUTION_WORKER_RETRY_MULTIPLIER': '2',
 'PORTAL_HTTP_HANDLER_WORKERS': '32',
 'PORTAL_LIBREOFFICE': None,
 'PORTAL_NOTICE_BOARD_CLASSIFIER_POLL_SECONDS': '5',
 'PORTAL_PAPER_GOOGLE_TIMEOUT_SECONDS': '3',
 'PORTAL_PUBLIC_ORIGIN': None,
 'PORTAL_REPO_COMMIT_LLM_API': '',
 'PORTAL_REPO_DESCRIPTION_LLM_API': None,
 'PORTAL_RESOURCE_INDEX_RECONCILE_SECONDS': '300',
 'PORTAL_ROUTER_BACKEND_TIMEOUT': '10800',
 'PORTAL_ROUTER_DEV_USERS': None,
 'PORTAL_SUMMARY_LONG_TERM_ROUNDS': '100',
 'PORTAL_SUMMARY_PHASE_ROUNDS': '20',
 'PORTAL_SUMMARY_TOTAL_CHARS': '5000',
 'PORTAL_TEST_MAX_CONCURRENCY': '32',
 'PORTAL_TEST_STORAGE_STATE': None,
 'PORTAL_TEST_TAU_ENABLED': '',
 'PORTAL_TEST_TAU_MAX_PARALLEL_MODULES': '8',
 'PORTAL_TEST_TAU_MODEL': '',
 'PORTAL_TEST_TAU_PROVIDER': 'codex'}


@dataclass(frozen=True)
class RuntimeConfiguration:
    instance: InstanceManifest | None = None
    component: str = ''
    web_deployment: str = ''
    build_id: str = ''
    local_services: frozenset[str] = frozenset()
    isa_routing: str = 'socket'
    society_read_worker: bool = False
    database_url: str | None = field(default=None, repr=False)
    database_namespace: str = ''
    resource_schema: str = 'resource_release'
    notifications_enabled: bool = True
    watch_filesystem: bool = True
    socket_paths: tuple[tuple[str, Path], ...] = ()
    options: tuple[tuple[str, str], ...] = ()
    signing_key_path: Path | None = None
    society_housekeeping_seconds: float = 300.0
    society_read_workers: int = field(default_factory=lambda: min(12, os.cpu_count() or 1))
    society_slow_lock_seconds: float = 1.0
    postgres_domain_pool_size: int = 8
    postgres_pool_size: int = 96
    postgres_pool_max_idle_seconds: float | None = None

    def option(self, name: str) -> str | None:
        default = _OPTION_DEFAULTS[name]
        selected = dict(self.options)
        if name in selected:
            return selected[name]
        if name == 'PORTAL_EXECUTION_WORKER_ID':
            return f'{self.manifest.name}:execution-worker'
        if name == 'PORTAL_EXECUTION_WORKER_HEALTH_PATH':
            return str(self.manifest.directory('runtime') / self.manifest.name / 'execution-worker-health.json')
        if name == 'PORTAL_TEST_STORAGE_STATE':
            return str(self.manifest.directory('runtime') / 'test-framework' / self.deployment / 'test-actor-storage-state.json')
        if name == 'PORTAL_REPO_COMMIT_LLM_API':
            return str(self.manifest.site_settings().get('deployment', {}).get('repo', {}).get('commit_llm_api', ''))
        if name == 'PORTAL_REPO_DESCRIPTION_LLM_API':
            return self.option('PORTAL_REPO_COMMIT_LLM_API')
        if name == 'PORTAL_ROUTER_DEV_USERS':
            return ','.join(self.manifest.site_settings().get('deployment', {}).get('router', {}).get('dev_users', []))
        if name == 'PORTAL_PUBLIC_ORIGIN':
            return self.manifest.site_settings().get('deployment', {}).get('auth', {}).get('public_origin', '')
        return default

    @property
    def postgres_pool_idle(self) -> float:
        if self.postgres_pool_max_idle_seconds is not None:
            return self.postgres_pool_max_idle_seconds
        return 60.0

    @property
    def manifest(self) -> InstanceManifest:
        # Retain the manifest owner's revision-aware path refresh.
        return self.instance if self.instance is not None else current_instance()

    @property
    def deployment(self) -> str:
        manifest = self.manifest
        selected = self.web_deployment or manifest.shared_deployment
        if selected not in manifest.deployments:
            raise ValueError('Deployment is not registered in the selected instance')
        return selected

    def service_mode(self, owner: str) -> str:
        return 'local' if self.owns_service(owner) or owner in self.local_services else 'client'

    def owns_service(self, owner: str) -> bool:
        return self.component == owner or (owner == 'web' and self.component == 'dev-web')

    def service_socket(self, owner: str) -> Path:
        overrides = dict(self.socket_paths)
        if owner in overrides:
            return overrides[owner]
        if owner == 'web':
            return self.manifest.deployment_runtime(self.deployment) / 'web-service.sock'
        return self.manifest.directory('runtime') / 's' / f'{owner}-service.sock'

    def rpc_signing_key_file(self, socket_path: str | Path | None = None) -> Path:
        if self.signing_key_path is not None:
            return self.signing_key_path
        socket = Path(socket_path) if socket_path is not None else self.service_socket('resource')
        return socket.with_name('resource-rpc-signing.key')

    @property
    def nats_url(self) -> str:
        return f"nats://127.0.0.1:{self.manifest.document['network']['nats_port']}"


def launch_environment(instance: InstanceManifest, component: str) -> dict[str, str]:
    """Only launch identity crosses exec; modes and paths are derived in process."""
    result = instance.service_environment(component) if component else {'PORTAL_INSTANCE_ROOT': str(instance.root)}
    result['PORTAL_PROCESS_COMPONENT'] = component
    return result


_configuration: RuntimeConfiguration | None = None


def configuration() -> RuntimeConfiguration:
    global _configuration
    if _configuration is None:
        # Read once, lazily: importing consumers does not freeze defaults.
        _configuration = RuntimeConfiguration(
            component=os.environ.get('PORTAL_PROCESS_COMPONENT', ''),
            options=tuple((name, os.environ[name]) for name in _OPTION_DEFAULTS if name in os.environ),
            web_deployment=os.environ.get('PORTAL_DEPLOYMENT', '').strip(),
            build_id=os.environ.get('PORTAL_BUILD_ID', '').strip(),
            society_housekeeping_seconds=float(os.environ.get('PORTAL_SOCIETY_HOUSEKEEPING_SECONDS', '300')),
            society_read_workers=int(os.environ.get('PORTAL_SOCIETY_READ_WORKERS', str(min(12, os.cpu_count() or 1)))),
            society_slow_lock_seconds=float(os.environ.get('PORTAL_SOCIETY_SLOW_LOCK_SECONDS', '1')),
            postgres_domain_pool_size=int(os.environ.get('PORTAL_POSTGRES_DOMAIN_POOL_SIZE') or 8),
            postgres_pool_size=int(os.environ.get('PORTAL_POSTGRES_POOL_SIZE') or 96),
            postgres_pool_max_idle_seconds=(float(os.environ['PORTAL_POSTGRES_POOL_MAX_IDLE_SECONDS']) if os.environ.get('PORTAL_POSTGRES_POOL_MAX_IDLE_SECONDS') else None),
        )
    return _configuration


def configure_process(*, component: str | None = None, society_read_worker: bool | None = None) -> RuntimeConfiguration:
    """Bind an executable entry point or a spawned Society read process."""
    global _configuration
    changes = {}
    if component is not None:
        changes['component'] = component
        changes['web_deployment'] = 'dev' if component == 'dev-web' else 'release' if component == 'web' else ''
    if society_read_worker is not None:
        changes['society_read_worker'] = society_read_worker
    _configuration = replace(configuration(), **changes)
    return _configuration


def bind_configuration(value: RuntimeConfiguration) -> None:
    """Bind explicit startup ports before importing/starting product consumers."""
    global _configuration
    _configuration = value


@contextmanager
def using_configuration(value: RuntimeConfiguration) -> Iterator[RuntimeConfiguration]:
    """Install explicit process ports, including for threads started in the scope.

    Test fixtures must finish their workers before leaving this scope. Production
    changes configuration only at process startup.
    """
    global _configuration
    previous = _configuration
    _configuration = value
    try:
        yield value
    finally:
        _configuration = previous
