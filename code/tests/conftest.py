import os
import secrets
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_host_service_manager(monkeypatch):
    from tests.core.management_common.host_service_isolation import protect_host_services
    protect_host_services(monkeypatch)


# pytest never uses the Portal database server, even when the shell loaded the
# Portal environment: it takes an explicit separate test server, or starts a
# disposable one for this session. Child processes inherit the same choice.
# The choice is made before the shell's instance selection is replaced below,
# so the selected instance's own database is known and refused.
from tests.core.management_common.postgres_test_database import TEMP_PREFIX, choose_test_database, mark_owner, production_addresses, sweep_abandoned_roots

_PRODUCTION_DATABASE_ADDRESSES = production_addresses(dict(os.environ))
from management_common import host_instances

_DEPLOYED_INSTANCE_ROOTS = tuple(sorted({
    Path(root) for root in (*host_instances.read_registry().values(), os.environ.get("PORTAL_INSTANCE_ROOT", ""))
    if root}))
_PYTEST_DATABASE_URL = choose_test_database(dict(os.environ))
os.environ["PORTAL_POSTGRES_TEST_DSN"] = _PYTEST_DATABASE_URL

# Every directory a case works in comes from this disposable instance's
# manifest. The fixture contains no credentials and installs no services; a
# case that needs other locations selects an instance of its own.
from tests.support.instance_test_support import write_instance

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

# Runtime credentials belong to the invoking Resident, never to isolated
# tests. Authorization transport cases install their own explicit files.
for environment_key in ("PORTAL_EXECUTION_CONTEXT_FILE", "PORTAL_AUTHORIZATION_CONTEXT_FILE"):
    os.environ.pop(environment_key, None)
# Directories left by sessions that were killed are removed first.
mark_owner(_PYTEST_DATABASE_ROOT)
sweep_abandoned_roots(Path(tempfile.gettempdir()))
from management_common.runtime_configuration import RuntimeConfiguration, bind_configuration, using_configuration

_TEST_CONFIGURATION = RuntimeConfiguration(
    database_url=_PYTEST_DATABASE_URL,
    database_namespace=_PYTEST_DATABASE_NAMESPACE,
    local_services=frozenset({'society', 'resource'}),
    isa_routing='local', resource_schema='resources',
    notifications_enabled=False, watch_filesystem=False,
)
bind_configuration(_TEST_CONFIGURATION)


from management_portal.society_service.application import (
    configure_default_domain_ports,
)
from tests.support.runtime_owner_support import drop_test_database_schemas, install_test_owner_storage, reset_port_overrides_for_tests, reset_test_database


configure_default_domain_ports()


_CODEX_RUNTIME_CATALOG = (Path(__file__).parents[1] / 'tests/fixtures/codex_runtime_catalog.json')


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
    config.addinivalue_line("markers", "isolated_storage_shape: the case may commit schema changes in its own namespace")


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
    from management_common.service import socket as service_socket; from management_common import service_rpc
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
    reset_port_overrides_for_tests()
    try:
        with pytest.MonkeyPatch.context() as patch:
            yield patch
    finally:
        reset_port_overrides_for_tests()


def _register_test_site(request, monkeypatch, root):
    # Store/adapter contracts exercise first registration, import and empty
    # sites. Keep their existing empty-store boundary without editing cases.
    if (request.path.stem in {"test_account_registrations", "test_execution_accounts"}
            or request.node.get_closest_marker("empty_execution_registrations")):
        return None
    from tests.support.account_registration_test_support import register_site_defaults

    return register_site_defaults(
        monkeypatch, root,
        legacy_codex_sockets="registered_execution_defaults" in request.fixturenames,
    )


def _prepare_test_site(request, monkeypatch, root):
    # Explicit fixture installation mirrors the published-content boundary;
    # owner contract tests retain their deliberately empty stores.
    if request.path.stem != 'test_published_builtins':
        from management_portal.permission_system import install_published_builtins
        from management_portal.permission_system.scheme.repository import builtin_documents
        install_published_builtins(builtin_documents())
    site = _register_test_site(request, monkeypatch, root)
    # The reset removes built-in Tool records along with the case data.
    # Registry contract cases deliberately exercise the empty registry.
    if request.path.stem not in {"test_portal_builtin_tools", "test_published_tool_content", "test_published_content_composition", "test_tool_resource"}:
        _install_test_portal_tools()
    if request.path.stem not in {'test_published_template_content', 'test_templates',
                                  'test_template_instruction_boundaries', 'test_template_store',
                                  'test_portal_builtin_tools', 'test_published_tool_content', 'test_published_content_composition'}:
        from management_portal.society_service.templates import builtins, store
        store.install_builtins(builtins.definitions())
    return site


@pytest.fixture(scope="session")
def installed_test_owner_storage():
    with using_configuration(_TEST_CONFIGURATION):
        install_test_owner_storage()


@pytest.fixture(autouse=True)
def isolate_portal_databases(request, monkeypatch, tmp_path, process_configuration_scope,
                             installed_test_owner_storage):
    from management_common import host_instances
    monkeypatch.setattr(host_instances, "user_home", lambda: tmp_path / "host-home")
    namespace = process_configuration_scope.database_namespace
    reset_test_database(_PYTEST_DATABASE_URL, namespace)
    try:
        if namespace != _PYTEST_DATABASE_NAMESPACE:
            install_test_owner_storage()
        yield _prepare_test_site(request, monkeypatch, tmp_path)
    finally:
        if namespace != _PYTEST_DATABASE_NAMESPACE:
            drop_test_database_schemas(_PYTEST_DATABASE_URL, namespace)
        else:
            reset_test_database(_PYTEST_DATABASE_URL, namespace)


@pytest.fixture(autouse=True)
def domain_permission_backend(isolate_portal_databases, monkeypatch):
    """Use a test double for business-domain cases, or the real PAR fixture for authorization cases."""
    from tests.support.permission_test_support import install_domain_test_backend
    install_domain_test_backend(monkeypatch)


@pytest.fixture
def registered_execution_defaults(isolate_portal_databases):
    """Compatibility name for the site's already registered default routes."""
    return isolate_portal_databases


@pytest.fixture
def registered_portal_tools(isolate_portal_databases):
    """Install the code-owned Tool identities in this case's Resource registry."""
    return _install_test_portal_tools()


def _install_test_portal_tools():
    from management_portal.resources.providers.tool import install_portal_tools, module_definitions

    return install_portal_tools(module_definitions())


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


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item):
    """Remove repositories from retained case directories after fixture teardown."""
    fixtures = getattr(item, "funcargs", None) or {}
    root = fixtures.get("tmp_path")
    factory = fixtures.get("tmp_path_factory")
    try:
        return (yield)
    finally:
        # pytest normally removes passing cases. Only inspect a remaining
        # per-case root, never a shared base or a link to an external checkout.
        if (isinstance(root, Path) and factory is not None and root.parent == factory.getbasetemp()
                and not root.is_symlink() and root.is_dir()):
            for directory, children, files in os.walk(root):
                if (".git" in children or ".git" in files
                        or ("HEAD" in files and "objects" in children and "refs" in children)):
                    children.clear()
                    shutil.rmtree(directory)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Release process-scoped stores before removing their temporary root."""

    del session, exitstatus
    drop_test_database_schemas(_PYTEST_DATABASE_URL, _PYTEST_DATABASE_NAMESPACE)
    _PYTEST_DATABASE_TEMP_DIR.cleanup()


@pytest.fixture
def isolated_portal_case(tmp_path: Path, request, isolate_portal_databases, process_configuration_scope):
    namespace = process_configuration_scope.database_namespace
    case_index = 0

    @contextmanager
    def isolate():
        nonlocal case_index
        case_index += 1
        case_path = tmp_path / f"c{case_index}"
        case_path.mkdir()
        reset_test_database(_PYTEST_DATABASE_URL, namespace)
        try:
            with pytest.MonkeyPatch.context() as site_patch:
                _prepare_test_site(request, site_patch, case_path)
                yield case_path
        finally:
            reset_test_database(_PYTEST_DATABASE_URL, namespace)

    return isolate


@pytest.fixture(autouse=True)
def process_configuration_scope(request):
    selected = _TEST_CONFIGURATION
    if request.node.get_closest_marker("isolated_storage_shape"):
        # Keep committed legacy DDL visible across connections inside one case.
        # The shard's installed owner schemas remain untouched.
        selected = replace(selected, database_namespace=f"shape_{os.getpid()}_{secrets.token_hex(4)}")
    with using_configuration(selected):
        yield selected
