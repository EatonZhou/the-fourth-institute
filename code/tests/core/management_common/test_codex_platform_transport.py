"""Native-service lifecycle and Codex's authenticated WebSocket wire contract.

:module: platform.core
"""
import json
from pathlib import Path
import sys
import threading
import time

import pytest

from management_common.file.permissions import atomic_write_private_bytes
from management_portal.execution.providers import codex_app_server_host as host


def test_windows_npm_entry_preserves_literal_api_overrides(tmp_path, monkeypatch):
    from management_common import code_environment, _windows_command
    binary = tmp_path / "Codex 中文" / "codex.cmd"
    entry = binary.parent / "node_modules/@openai/codex/bin/codex.js"
    entry.parent.mkdir(parents=True)
    entry.write_text("// npm entry")
    node = tmp_path / "node.exe"
    monkeypatch.setattr(code_environment, "native_binary", lambda code, name: node)
    override = 'model_providers.portal_api.base_url="http://127.0.0.1:1234/a%20b?x=1&y=2"'
    command = host._codex_command(binary, platform="win32") + ["app-server", "-c", override]
    argv, executable = _windows_command.prepare(command)
    assert argv == [str(node), str(entry), "app-server", "-c", override]
    assert executable == str(node)


def test_windows_npm_entry_missing_is_explicit(tmp_path):
    with pytest.raises(ValueError, match="JavaScript entry"):
        host._codex_command(tmp_path / "codex.cmd", platform="win32")


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
    script = tmp_path / "codex.py"
    script.write_text('''
import base64, hashlib, signal, socket, sys
if "--ws-auth" not in sys.argv:
    raise SystemExit(5)
digest=sys.argv[sys.argv.index("--ws-token-sha256")+1]
listener=socket.socket()
listener.bind(("127.0.0.1",0));listener.listen()
print("  listening on: ws://127.0.0.1:%s"%listener.getsockname()[1],file=sys.stderr,flush=True)
while True:
    connection,_=listener.accept()
    with connection:
        raw=b""
        while b"\\r\\n\\r\\n" not in raw:
            chunk=connection.recv(4096)
            if not chunk:break
            raw+=chunk
        fields={}
        for line in raw.decode().split("\\r\\n")[1:]:
            if ":" in line:
                k,v=line.split(":",1);fields[k.lower()]=v.strip()
        token=fields.get("authorization","").removeprefix("Bearer ")
        if hashlib.sha256(token.encode()).hexdigest()!=digest:
            connection.sendall(b"HTTP/1.1 401 Unauthorized\\r\\n\\r\\n");continue
        key=fields["sec-websocket-key"]+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        accept=base64.b64encode(hashlib.sha1(key.encode()).digest())
        connection.sendall(b"HTTP/1.1 101 Switching Protocols\\r\\nSec-WebSocket-Accept: "+accept+b"\\r\\n\\r\\n")
        connection.recv(4096)
''')
    actual = host.spawn_process
    processes = []
    def spawn(command, **kwargs):
        process = actual([sys.executable, str(script), *command[1:]], **kwargs)
        processes.append(process)
        return process
    monkeypatch.setattr(host, "spawn_process", spawn)
    return script, processes


def start_host(tmp_path, account_home=None, platform="win32"):
    endpoint = tmp_path / "endpoint.json"
    stop = threading.Event()
    failures = []
    def run():
        try:
            host.run_host(endpoint, Path(sys.executable), account_home or tmp_path, stop,
                          platform=platform, startup_timeout=2)
        except BaseException as error:
            failures.append(error)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 4
    while not endpoint.exists() and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.02)
    return endpoint, stop, thread, failures


def test_host_readiness_authentication_and_stop_cleanup(tmp_path, fake_codex):
    endpoint, stop, thread, failures = start_host(tmp_path)
    try:
        assert not failures
        transport = host.connect_transport(endpoint)
        transport.close()
        record = json.loads(endpoint.read_text())
        record["token"] = "f" * 64
        atomic_write_private_bytes(endpoint, json.dumps(record).encode())
        with pytest.raises(OSError, match="401"):
            host.connect_transport(endpoint)
    finally:
        stop.set(); thread.join(5)
    assert not thread.is_alive()
    assert not failures
    assert all(process.poll() is not None for process in fake_codex[1])
    # An older service must leave a successor's descriptor untouched.
    assert json.loads(endpoint.read_text())["token"] == "f" * 64


def test_normal_stop_removes_owned_endpoint(tmp_path, fake_codex):
    endpoint, stop, thread, failures = start_host(tmp_path)
    assert endpoint.exists(), failures
    stop.set(); thread.join(5)
    assert not thread.is_alive()
    assert not failures
    assert not endpoint.exists()
    assert fake_codex[1][0].poll() is not None


@pytest.mark.parametrize("saved", [None, {}, {"HTTPS_PROXY": "http://127.0.0.1:8888"}])
def test_native_host_ignores_application_proxies_at_startup(tmp_path, fake_codex, monkeypatch, saved):
    from management_common.portal import network as portal_network
    monkeypatch.setenv("HTTPS_PROXY", "http://stale.invalid:1")
    inherited = {"HTTPS_PROXY": "http://127.0.0.1:9999"}
    monkeypatch.setattr(portal_network, "saved_proxy_environment", lambda: saved)
    monkeypatch.setattr(portal_network, "inherited_proxy_environment", lambda: inherited)
    actual = host.spawn_process
    observed = []
    def spawn(command, **kwargs):
        observed.append(kwargs["env"])
        return actual(command, **kwargs)
    monkeypatch.setattr(host, "spawn_process", spawn)
    endpoint, stop, thread, failures = start_host(tmp_path)
    try:
        assert endpoint.exists(), failures
        assert "HTTPS_PROXY" not in observed[0]
        assert observed[0]["CODEX_HOME"] == str(tmp_path)
    finally:
        stop.set(); thread.join(5)
    assert not failures


def test_startup_timeout_reaps_process_and_never_advertises(tmp_path, fake_codex):
    fake_codex[0].write_text("import time;time.sleep(60)")
    endpoint = tmp_path / "endpoint.json"
    with pytest.raises(TimeoutError):
        host.run_host(endpoint, Path(sys.executable), tmp_path, threading.Event(),
                      platform="win32", startup_timeout=0.15)
    assert fake_codex[1][0].poll() is not None
    assert not endpoint.exists()


@pytest.mark.parametrize("tag", [None, "archive.codex-websocket.v9"])
def test_endpoint_reads_same_loopback_binding_regardless_of_label(tmp_path, tag):
    endpoint = tmp_path / "endpoint.json"
    record = {"host": "127.0.0.1", "port": 21234, "token": "a" * 64}
    if tag is not None:
        record["schema"] = tag
    atomic_write_private_bytes(endpoint, json.dumps(record).encode())
    assert host._read_endpoint(endpoint) == record
    atomic_write_private_bytes(endpoint, json.dumps({**record, "token": "invalid"}).encode())
    with pytest.raises(ValueError, match="endpoint"):
        host._read_endpoint(endpoint)


def test_endpoint_cannot_redirect_credentials_to_network(tmp_path):
    endpoint = tmp_path / "endpoint.json"
    atomic_write_private_bytes(endpoint, json.dumps({"schema":host._SCHEMA, "host":"example.com",
                               "port":80, "token":"a"*64}).encode())
    with pytest.raises(ValueError, match="endpoint"):
        host.connect_transport(endpoint)


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX endpoint replacement')
@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_posix_uses_loopback_descriptor_and_replaces_previous_socket(tmp_path, fake_codex, monkeypatch, platform):
    """The endpoint lives at the instance path, never in the CLI's temp sockets."""
    actual = host.spawn_process
    commands = []
    def spawn(command, **kwargs):
        commands.append(command)
        return actual(command, **kwargs)
    monkeypatch.setattr(host, "spawn_process", spawn)
    endpoint = tmp_path / "endpoint.json"
    # An earlier Unix-socket service left an alias whose temp target was cleaned.
    endpoint.symlink_to(tmp_path / "cleaned-temp" / "daemon.sock")
    _, stop, thread, failures = start_host(tmp_path, platform=platform)
    try:
        deadline = time.monotonic() + 4
        while endpoint.is_symlink() and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(.02)
        assert endpoint.is_file() and not endpoint.is_symlink() and not failures
        host.connect_transport(endpoint).close()
        listen = commands[0][commands[0].index("--listen") + 1]
        assert listen == "ws://127.0.0.1:0"
    finally:
        stop.set(); thread.join(5)
    assert not failures and not endpoint.exists()


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX endpoint ownership')
def test_startup_failure_leaves_previous_endpoint(tmp_path, fake_codex):
    fake_codex[0].write_text('import time;time.sleep(60)')
    endpoint = tmp_path / 'previous.sock'
    endpoint.symlink_to(tmp_path / 'previous-target')
    with pytest.raises(TimeoutError):
        host.run_host(endpoint, Path(sys.executable), tmp_path, threading.Event(),
                      platform='linux', startup_timeout=.1)
    assert endpoint.is_symlink()
    assert fake_codex[1][0].poll() is not None


def test_two_instance_hosts_share_home_and_stop_independently(tmp_path, fake_codex):
    home = tmp_path / 'shared-account'
    hosts = []
    try:
        for name in ('instance-a', 'instance-b'):
            folder = tmp_path / name
            folder.mkdir()
            hosts.append(start_host(folder, account_home=home))
        for endpoint, stop, thread, failures in hosts:
            assert endpoint.exists() and not failures
            host.connect_transport(endpoint).close()
        assert len(fake_codex[1]) == 2 and all(p.poll() is None for p in fake_codex[1])
        hosts[0][1].set(); hosts[0][2].join(5)
        assert not hosts[0][0].exists()
        host.connect_transport(hosts[1][0]).close()
        assert fake_codex[1][1].poll() is None
    finally:
        for endpoint, stop, thread, failures in hosts:
            stop.set(); thread.join(5)
    assert all(not thread.is_alive() and not errors for _, _, thread, errors in hosts)
