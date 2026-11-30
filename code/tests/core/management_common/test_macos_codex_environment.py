"""Codex survives the clean launchd environment, without exposing credentials.

A launch agent carries only the instance selection; the launcher derives the
code-owned Codex entry, its Node runtime and the registered account ID.

:module: execution.providers
:profiles: local.fixture
:risk: no-external-side-effects
"""
from tests.support.runtime_configuration_support import configured_runtime
from management_common.runtime_configuration import configuration
from pathlib import Path
import json
import os
import plistlib
import shlex
import subprocess
import sys
import time
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from management_common import tfi_release_platform_macos as adapter

COMPONENT = "codex-app-server@one"


@pytest.fixture
def launch_database():
    # A clean exec opens the selected instance's fixed owner schemas. Place
    # those schemas in a disposable database on the isolated pytest server.
    test_dsn = configuration().database_url
    assert test_dsn and configuration().database_namespace.startswith("pytest_")
    name = "codex_launch_" + uuid4().hex
    identifier = sql.Identifier(name)
    with psycopg.connect(test_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            yield make_conninfo(test_dsn, dbname=name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(identifier))


@pytest.fixture
def account(tmp_path, monkeypatch, launch_database):
    from management_common import code_environment
    from management_common.instance.manifest import load
    from tests.support.provider_service_test_support import provider_instance, real_provider_links
    links = real_provider_links()
    root, runtimes = provider_instance(monkeypatch, tmp_path, components=(COMPONENT,))
    # npm's CLI launcher finds its interpreter through /usr/bin/env node; the
    # stand-in "node" is this Python, provided as the code's native Node.
    tools = tmp_path / "native node"
    tools.mkdir()
    (tools / "node").symlink_to(sys.executable)
    real_native = code_environment.native_binary
    monkeypatch.setattr(code_environment, "native_binary",
                        lambda code, package: tools / "node" if package == "node" else real_native(code, package))
    binary = runtimes / "codex"
    binary.write_text("#!/usr/bin/env node\n" + ((Path(__file__).parents[3] / 'tests/fixtures/codex_env_server.py')).read_text())
    binary.chmod(0o755)
    home = tmp_path / "account"
    home.mkdir()
    from management_portal.execution.accounts import registrations as account_registrations
    from management_common.file.permissions import atomic_write_private_bytes

    instance = load(root)
    atomic_write_private_bytes(root / "secrets/postgres.env",
                               ("PORTAL_DATABASE_URL=" + shlex.quote(launch_database) + "\n").encode())
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.setenv("CODEX_HOME", "/another/account/must-not-inherit")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key-must-not-be-in-definitions")
    # Both the parent launcher and the child use the selected instance's
    # endpoint, with the same unprefixed owner schema as an installed site.
    with configured_runtime(instance=instance, database_url="", database_namespace=""):
        database = account_registrations.database()
        try:
            database.install()
            account_registrations.create_registration({"account_id": "one", "provider": "codex", "route_id": "clean_launch",
                "kind": "subscription_login", "config": {"account_dir": str(home)}}, "test")
            yield instance
        finally:
            database.database.close()
    assert real_provider_links() == links


def test_launchd_definition_carries_only_the_instance(account):
    content = adapter.manifest_unit_text(account, COMPONENT)
    job = plistlib.loads(content.encode())
    assert job["EnvironmentVariables"] == {"PORTAL_INSTANCE_ROOT": str(account.root)}
    assert job["ProgramArguments"][1:] == ["-m", 'management_portal.execution.shared.service_runtime', "--component", COMPONENT]
    assert "fixture-key" not in content and "must-not-inherit" not in content


def test_launcher_uses_code_owned_entry_and_registered_account(account):
    from management_common.code_environment import provider_entry
    from management_portal.execution.shared.service_runtime import component_command
    command, environment = component_command(account, COMPONENT)
    entry = provider_entry("codex_binary", account)
    assert command[command.index("--binary") + 1] == str(entry) and entry.is_relative_to(account.root.parent)
    assert command[command.index("--account-id") + 1] == "one"
    assert not (account.root / "runtime/provider-accounts").exists()
    assert not {"CODEX_HOME", "OPENAI_API_KEY"} & environment.keys()
    assert environment["PATH"].split(os.pathsep)[0].endswith("native node")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX executable")
def test_clean_launchd_environment_can_start_npm_entry_and_connect(account, monkeypatch):
    from management_portal.execution.shared.service_runtime import component_command, working_directory
    from management_portal.execution.providers.codex_app_server_host import connect_transport
    # The isolated instance has no installed code venv.  Use the test runner's
    # already prepared interpreter while exercising the actual clean launcher.
    from management_common import code_environment
    monkeypatch.setattr(code_environment, "runtime_python", lambda _code: Path(sys.executable))
    command, environment = component_command(account, COMPONENT)
    assert environment["PORTAL_INSTANCE_ROOT"] == str(account.root)
    assert "PORTAL_DATABASE_NAMESPACE" not in environment
    endpoint = Path(command[command.index("--socket") + 1])
    cwd = working_directory(account, COMPONENT)
    broken = subprocess.run(command, cwd=cwd, env={**environment, "PATH": os.defpath},
                            capture_output=True, text=True, timeout=20)
    assert broken.returncode != 0 and not endpoint.exists()
    process = subprocess.Popen(command, cwd=cwd, env=environment,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 20
        while not endpoint.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        assert endpoint.is_file(), process.communicate(timeout=1)[1].decode() if process.poll() is not None else "endpoint never appeared"
        # The endpoint is a private descriptor inside the instance runtime.
        assert endpoint.is_relative_to(account.directory("runtime"))
        connect_transport(endpoint).close()
    finally:
        process.terminate()
        process.communicate(timeout=10)
    assert process.returncode == 0
    assert not endpoint.exists()
