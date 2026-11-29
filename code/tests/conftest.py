import os
import secrets
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_host_service_manager(monkeypatch):
    from tests.cases.host_service_isolation import protect_host_services
    protect_host_services(monkeypatch)


# pytest never uses the Portal database server, even when the shell loaded the
# Portal environment: it takes an explicit separate test server, or starts a
# disposable one for this session. Child processes inherit the same choice.
# The choice is made before the shell's instance selection is replaced below,
# so the selected instance's own database is known and refused.
from tests.cases.postgres_test_database import (
    TEMP_PREFIX,
    choose_test_database,
    mark_owner,
    production_addresses,
    sweep_abandoned_roots,
)

_PRODUCTION_DATABASE_ADDRESSES = production_addresses(dict(os.environ))
from management_common import host_instances

_DEPLOYED_INSTANCE_ROOTS = tuple(sorted({
    Path(root) for root in (*host_instances.read_registry().values(), os.environ.get("PORTAL_INSTANCE_ROOT", ""))
    if root}))
_PYTEST_DATABASE_URL = choose_test_database(dict(os.environ))
os.environ["PORTAL_DATABASE_URL"] = _PYTEST_DATABASE_URL
os.environ["PORTAL_POSTGRES_TEST_DSN"] = _PYTEST_DATABASE_URL

# Every directory a case works in comes from this disposable instance's
# manifest. The fixture contains no credentials and installs no services; a
# case that needs other locations selects an instance of its own.
from tests.cases.instance_test_support import write_instance

_PYTEST_DATABASE_TEMP_DIR = tempfile.TemporaryDirectory(prefix="tfi-portal-pytest-")
_PYTEST_DATABASE_ROOT = Path(_PYTEST_DATABASE_TEMP_DIR.name).resolve()
write_instance(_PYTEST_DATABASE_ROOT)
os.environ["PORTAL_INSTANCE_ROOT"] = str(_PYTEST_DATABASE_ROOT)

# Native-client tests use the programs the code tree's dependencies installed.
from management_common.code_environment import provider_directory, provider_entry

_INSTALLED_PROVIDER_RUNTIME_ROOT = provider_directory()
_INSTALLED_CODEX_BINARY = provider_entry("codex_binary")
if not _INSTALLED_CODEX_BINARY.is_file():
    _INSTALLED_CODEX_BINARY = Path(shutil.which("codex")).resolve() if shutil.which("codex") else None


@pytest.fixture(scope="session")
def installed_provider_paths():
    claude_sdk = provider_entry("claude_runtime_current")
    claude = next(claude_sdk.glob("lib/python*/site-packages/claude_agent_sdk/_bundled/claude"), None)
    return {
        "runtime_root": _INSTALLED_PROVIDER_RUNTIME_ROOT,
        "codex_binary": _INSTALLED_CODEX_BINARY,
        "claude_binary": claude,
        "claude_app_server": provider_entry("claude_app_server_current"),
        "opencode_binary": provider_entry("opencode_runtime_current") / "bin/opencode",
        "dsh_runtime": provider_entry("dsh_runtime_current"),
    }


@pytest.fixture(scope="session")
def session_instance_root():
    """The disposable instance every case starts in."""
    return _PYTEST_DATABASE_ROOT


@pytest.fixture(scope="session")
def deployed_instance_roots():
    """Root directories of every instance this user runs, which no case may write."""
    return _DEPLOYED_INSTANCE_ROOTS


@pytest.fixture(scope="session")
def production_database_addresses():
    """The (host, port) of every Portal database server this user runs."""
    return _PRODUCTION_DATABASE_ADDRESSES

_PYTEST_DATABASE_NAMESPACE = (
    f"pytest_{os.getpid()}_{secrets.token_hex(4)}"
)
os.environ["PORTAL_DATABASE_NAMESPACE"] = _PYTEST_DATABASE_NAMESPACE

# Runtime credentials belong to the invoking Resident, never to isolated
# tests. Authorization transport cases install their own explicit files.
for environment_key in ("PORTAL_EXECUTION_CONTEXT_FILE", "PORTAL_AUTHORIZATION_CONTEXT_FILE"):
    os.environ.pop(environment_key, None)
# A Worker's small deployment pools would starve the concurrency cases; tests
# use the code defaults, and cases that size a pool set it themselves.
for environment_key in ("PORTAL_POSTGRES_DOMAIN_POOL_SIZE", "PORTAL_POSTGRES_POOL_SIZE"):
    os.environ.pop(environment_key, None)
# A case never reaches a deployed service: an owner socket inherited from a
# Worker's environment is dropped, so every socket comes from the case's
# instance runtime directory.
for environment_key in ("PORTAL_SOCIETY_SERVICE_SOCKET", "PORTAL_RESOURCE_SERVICE_SOCKET",
                        "PORTAL_EXECUTION_SERVICE_SOCKET"):
    os.environ.pop(environment_key, None)


# Directories left by sessions that were killed are removed first.
mark_owner(_PYTEST_DATABASE_ROOT)
sweep_abandoned_roots(Path(tempfile.gettempdir()))
# File-watcher cases create their own bounded temporary watches.
os.environ["PORTAL_RESOURCE_INDEX_WATCH"] = "0"
# Domain tests use the in-process notification hub, not a deployed NATS
# server. Transport cases explicitly enable or replace their own client.
os.environ["PORTAL_NATS_ENABLED"] = "0"
# Cases run SocietyService, ResourceService and every HATG owner in process
# over the namespaced test database, even when started from a deployed Worker
# or a Resident, whose environment selects the deployed services' clients.
os.environ["PORTAL_SOCIETY_SERVICE_MODE"] = "local"
os.environ["PORTAL_RESOURCE_SERVICE_MODE"] = "local"
os.environ["PORTAL_ISA_ROUTING"] = "local"

from management_portal.society_service.application import (
    configure_default_domain_ports,
)
from management_portal.execution.agent_data_store import (
    reset_agent_data_store_for_tests,
)
from management_portal.society_service.state_store import (
    reset_lineage_data_store_for_tests,
)
from management_portal.society_service.resident_conversation_stream import (
    reset_repositories_for_tests,
)


configure_default_domain_ports()


def _reset_process_stores() -> None:
    from management_portal import resource_index_backend
    from management_portal.notifications import close_notifications

    close_notifications()

    with resource_index_backend._SERVICE_LOCK:
        resource_index = resource_index_backend._SERVICE
        resource_index_backend._SERVICE = None
    if resource_index is not None:
        resource_index.adapter_layer.stop()
    reset_agent_data_store_for_tests()
    reset_lineage_data_store_for_tests()
    from management_portal.resources.registry_store import reset_registry_store_for_tests

    reset_registry_store_for_tests()
    reset_repositories_for_tests()
    from management_portal.execution.harness_evolution import PolicyCellCache

    PolicyCellCache.reset_for_tests()
    # The permission system caches each principal's entries by revision; a
    # truncated instance starts its revisions again, so the cache goes too.
    from management_portal import permission_system

    permission_system.forget_implementation()
    permission_system._MODE = None
    from management_common.postgres_database import close_all_database_pools

    close_all_database_pools()


def _truncate_test_schemas() -> None:
    """Reset test data without changing the production database route."""

    _reset_process_stores()
    import psycopg
    from psycopg import sql
    from management_portal.society_service.workspace_dependencies import _MOVE_EPOCH

    prefix = f"{_PYTEST_DATABASE_NAMESPACE}_"
    contract_tables = {
        "agent_store_meta",
        "execution_store_meta",
        "lineage_meta",
        "projection_meta",
        "resource_index_meta",
        "registry_meta",
        "state_schema",
    }
    for attempt in range(5):
        try:
            # A case may remove/change the route while checking configuration.
            # Cleanup always targets the isolated server selected at startup.
            with psycopg.connect(_PYTEST_DATABASE_URL, autocommit=True) as connection:
                all_tables = list(connection.execute(
                    "SELECT schemaname, tablename FROM pg_tables "
                    "WHERE schemaname LIKE %s ORDER BY schemaname, tablename",
                    (f"{prefix}%",),
                ))
                tables = [row for row in all_tables if str(row[1]) not in contract_tables]
                # Keep installation metadata, including the Workspace move
                # fence epoch. A Lineage timer lease belongs to just one case.
                for schema, table in all_tables:
                    if str(table) == "lineage_meta":
                        connection.execute(
                            sql.SQL("DELETE FROM {} WHERE NOT (key = ANY(%s))").format(
                                sql.Identifier(str(schema), str(table))
                            ),
                            (["schema", "user_pending_requests", _MOVE_EPOCH],),
                        )
                if tables:
                    relation_list = sql.SQL(", ").join(
                        sql.Identifier(str(schema), str(table))
                        for schema, table in tables
                    )
                    connection.execute(
                        sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(
                            relation_list
                        )
                    )
            break
        except psycopg.errors.DeadlockDetected:
            if attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))
    _reset_process_stores()


# The Lineage domain ports forward every attribute they do not hold to their
# bound implementation.  monkeypatch.setattr on a port restores the original
# by writing it onto the port, which then never forwards that name again: after
# test_session_restart patched execution_port.health and friends, later tests
# that patched execution_client were bypassed and failed only in that order.
_DOMAIN_PORT_FIELDS = frozenset({"_name", "_implementation", "_lock", "_bound", "_handler"})


def _unpin_domain_ports() -> None:
    from management_portal.society_service import domain_ports

    for value in list(vars(domain_ports).values()):
        if isinstance(value, type) or type(value).__module__ != domain_ports.__name__:
            continue
        for port in (value, vars(value).get("_bound")):
            if port is None:
                continue
            for name in [name for name in vars(port) if name not in _DOMAIN_PORT_FIELDS]:
                del vars(port)[name]


_CODEX_RUNTIME_CATALOG = Path(__file__).parent / "cases" / "fixtures" / "codex_runtime_catalog.json"


@pytest.fixture(autouse=True)
def recorded_codex_runtime_catalog(monkeypatch):
    """A case without its own ExecutionService reads a recorded Codex catalog.

    Cases used to get the model catalog from the deployed Release service
    through the client's peer fallback.  A case that runs an ExecutionService
    in its root still gets that service's catalog, and a case that needs
    another catalog replaces this one with its own fake.
    """
    import copy
    import json

    from management_portal.execution.service import ExecutionService
    from management_portal.execution.transport import ExecutionServiceUnavailable

    recorded = json.loads(_CODEX_RUNTIME_CATALOG.read_text(encoding="utf-8"))
    original = ExecutionService.runtime_catalog

    def runtime_catalog(self, account_id="", *, backend="", include_backends=False):
        try:
            return original(self, account_id, backend=backend, include_backends=include_backends)
        except ExecutionServiceUnavailable:
            if backend in {"", "codex"} and not include_backends:
                return copy.deepcopy(recorded)
            raise

    monkeypatch.setattr(ExecutionService, "runtime_catalog", runtime_catalog)


def pytest_configure(config):
    config.addinivalue_line("markers", "service_restart_wait: the case tests how a client waits for a restarting service")
    config.addinivalue_line("markers", "empty_execution_registrations: the case owns its execution registration data")


@pytest.fixture(autouse=True)
def absent_services_fail_at_once(isolate_portal_databases, request, monkeypatch):
    """A case's Portal services are not restarting, so a client does not wait for them.

    Clients wait up to ``SERVICE_RESTART_WAIT_SECONDS`` for a service socket
    that is absent or refuses, as a publication restarts it.  A case runs no
    ExecutionService or SocietyService of its own, so every call to one
    stalled that long before its fallback (a Family case took minutes).
    Cases of the wait itself are marked ``service_restart_wait``.
    """

    del isolate_portal_databases  # set up first, so it is torn down after monkeypatch
    if request.node.get_closest_marker("service_restart_wait"):
        return
    from management_common import service_socket, service_rpc
    from management_portal.hatg import socket_rpc

    original = service_socket.connect_service

    def connect_at_once(paths, *, timeout, restart_wait=0.0):
        return original(paths, timeout=timeout, restart_wait=0.0)

    for module in (service_rpc, socket_rpc):
        monkeypatch.setattr(module, "connect_service", connect_at_once)


@pytest.fixture
def monkeypatch():
    """Undo test patches before removing attributes pinned on forwarding ports.

    Own the standard MonkeyPatch lifetime here: an independent autouse
    finalizer can otherwise delete a patched attribute before undo restores
    (or deletes) it. All fixtures using monkeypatch share this same lifetime.
    """
    _unpin_domain_ports()
    try:
        with pytest.MonkeyPatch.context() as patch:
            yield patch
    finally:
        _unpin_domain_ports()


def _register_test_site(request, monkeypatch, root):
    # Store/adapter contracts exercise first registration, import and empty
    # sites. Keep their existing empty-store boundary without editing cases.
    if (request.path.stem in {"test_account_registrations", "test_execution_accounts"}
            or request.node.get_closest_marker("empty_execution_registrations")):
        return None
    from tests.cases.account_registration_test_support import register_site_defaults

    return register_site_defaults(
        monkeypatch, root,
        legacy_codex_sockets="registered_execution_defaults" in request.fixturenames,
    )


@pytest.fixture(autouse=True)
def isolate_portal_databases(request, monkeypatch, tmp_path):
    from management_common import host_instances
    monkeypatch.setattr(host_instances, "user_home", lambda: tmp_path / "host-home")
    _truncate_test_schemas()
    try:
        yield _register_test_site(request, monkeypatch, tmp_path)
    finally:
        _truncate_test_schemas()


@pytest.fixture(autouse=True)
def permission_system_off(isolate_portal_databases, monkeypatch: pytest.MonkeyPatch):
    """Cases run with the permission system switched off unless they ask for it.

    A case of permissions turns it on with ``permission_test_support.permissions``
    (the default scheme on an instance the case builds).
    """

    del isolate_portal_databases  # set up first, so it is torn down after monkeypatch
    from management_portal import permission_system

    monkeypatch.setattr(permission_system, "configured_mode", lambda: permission_system.OPEN)


@pytest.fixture
def registered_execution_defaults(isolate_portal_databases):
    """Compatibility name for the site's already registered default routes."""
    return isolate_portal_databases


@pytest.fixture
def registered_portal_tools(isolate_portal_databases):
    """Install the code-owned Tool identities in this case's Resource registry."""
    from management_portal.resources.providers.tool import ensure_portal_tools

    return ensure_portal_tools()


@pytest.fixture(autouse=True)
def isa_result_contract(isolate_portal_databases, monkeypatch: pytest.MonkeyPatch):
    """With ISA_RESULT_CONTRACT=1, fail a test whose instruction handler
    returned a result without a field its declaration marks as required."""

    del isolate_portal_databases  # set up first, so it is torn down after monkeypatch
    if os.getenv("ISA_RESULT_CONTRACT") != "1":
        yield
        return
    from management_portal.hatg import kernel
    from management_portal.hatg.catalog import instruction_catalog

    violations: list[str] = []
    original = kernel.OwnerBinding.handler

    def handler(self, name):
        inner = original(self, name)
        required = [field.name for field in instruction_catalog()[name].result if field.required]

        def checked(invocation):
            result = inner(invocation)
            if isinstance(result, dict):
                missing = [field for field in required if field not in result]
                if missing:
                    violations.append(f"{name} result lacks {missing}")
            return result

        return checked

    monkeypatch.setattr(kernel.OwnerBinding, "handler", handler)
    yield
    assert not violations, "; ".join(sorted(set(violations)))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Release process-scoped stores before removing their temporary root."""

    del session, exitstatus
    _reset_process_stores()
    import psycopg
    from psycopg import sql

    with psycopg.connect(_PYTEST_DATABASE_URL, autocommit=True) as connection:
        schemas = [
            str(row[0])
            for row in connection.execute(
                "SELECT nspname FROM pg_namespace WHERE nspname LIKE %s",
                (f"{_PYTEST_DATABASE_NAMESPACE}_%",),
            )
            if str(row[0]).startswith(f"{_PYTEST_DATABASE_NAMESPACE}_")
        ]
        for schema in schemas:
            connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
            )
    _PYTEST_DATABASE_TEMP_DIR.cleanup()


@pytest.fixture
def isolated_portal_case(tmp_path: Path, request, isolate_portal_databases):
    case_index = 0

    @contextmanager
    def isolate():
        nonlocal case_index
        case_index += 1
        case_path = tmp_path / f"c{case_index}"
        case_path.mkdir()
        _truncate_test_schemas()
        try:
            with pytest.MonkeyPatch.context() as site_patch:
                _register_test_site(request, site_patch, case_path)
                yield case_path
        finally:
            _truncate_test_schemas()

    return isolate
