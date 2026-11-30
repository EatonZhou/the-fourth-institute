"""Real local Codex protocol startup, with no credentials or model execution.

:module: execution.providers
:profiles: local.fixture
:risk: no-external-side-effects
"""
import os
from pathlib import Path
import threading
import time

import pytest

from management_portal.execution.providers import codex_app_server_host as host


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable")
@pytest.mark.parametrize("long_path", [False, True])
def test_real_codex_start_initialize_catalog_and_cleanup(tmp_path, monkeypatch, installed_provider_paths, long_path):
    from management_common.portal import network as portal_network
    from management_portal.execution.providers import codex_app_server_client as client_module
    binary = installed_provider_paths["codex_binary"]
    if not binary or not Path(binary).is_file():
        pytest.skip("Codex CLI is not installed")
    # Endpoint length is unconstrained: no AF_UNIX path is involved.
    endpoint = tmp_path / ("实例" * 40 if long_path else "short") / "codex.sock"
    home = tmp_path / "empty-account"
    home.mkdir()
    # Never pass the invoking Resident's auth, proxy or provider environment.
    clean = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(tmp_path / "home"),
             "LANG": "C.UTF-8", "CODEX_HOME": str(home)}
    actual_spawn = host.spawn_process
    def spawn(command, **kwargs):
        return actual_spawn(command, **{**kwargs, "env": clean})
    monkeypatch.setattr(host, "spawn_process", spawn)
    monkeypatch.setattr(portal_network, "saved_proxy_environment", lambda: {})
    stop, errors = threading.Event(), []
    def run():
        try:
            host.run_host(endpoint, binary, home, stop, startup_timeout=10)
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=run)
    client = client_module.CodexAppServerClient(endpoint, request_timeout_seconds=5)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not endpoint.exists() and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.02)
        assert endpoint.is_file(), errors
        assert not errors
        models = client.request("model/list", {})
        assert models["data"]
        account = client.request("account/read", {})
        assert account.get("account") is None
    finally:
        client.close()
        stop.set()
        thread.join(15)
    assert not thread.is_alive()
    assert not errors
    assert not endpoint.exists()
