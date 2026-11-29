"""Native service host and transport for a single Codex account.

Codex's app-server listens on an authenticated loopback WebSocket on every
platform. The OS chooses the port; a private descriptor at the instance-owned
endpoint path publishes the port and capability token. The CLI's own Unix
daemon sockets live under the system temporary directory, which the OS and
other tools may clean at any time, so they are never part of the endpoint.
No Portal JSON-RPC or model protocol is translated here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time

from management_common.file_permissions import atomic_write_private_bytes, ensure_private_directory, read_private_bytes
from management_common.local_ipc import rendezvous_path
from management_common.process_runtime import install_shutdown_handlers, restore_shutdown_handlers, spawn_process, terminate_process_tree
from .provider_websocket import WebSocketTransport

_SCHEMA = "portal.codex-websocket.v1"
_ADDRESS = re.compile(r"listening on: ws://127\.0\.0\.1:(\d+)")


def _platform(platform):
    selected = platform or sys.platform
    if selected not in {"linux", "darwin", "win32"}:
        raise NotImplementedError(f"Unsupported Codex service platform: {selected}")
    return selected


def _read_endpoint(path):
    raw = read_private_bytes(rendezvous_path(path))
    if len(raw) > 4096:
        raise ValueError("Invalid Codex endpoint")
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get("host") != "127.0.0.1"
            or type(data.get("port")) is not int or not 0 < data["port"] < 65536
            or not isinstance(data.get("token"), str) or not re.fullmatch(r"[a-f0-9]{64}", data["token"])):
        raise ValueError("Invalid Codex endpoint")
    return data


def connect_transport(path, *, timeout=15.0):
    """Return an authenticated WebSocket, closing the socket on every failure."""
    record = _read_endpoint(path)
    connection = socket.create_connection(("127.0.0.1", record["port"]), timeout=timeout)
    try:
        transport = WebSocketTransport(connection, bearer_token=record["token"])
        connection.settimeout(None)
        return transport
    except BaseException:
        connection.close()
        raise


def _publish(descriptor, record):
    """Publish the descriptor, replacing an earlier Unix-socket generation.

    Such a service left a socket, or an alias to the CLI's temp daemon socket,
    at the endpoint. Private-file replacement refuses those types by design, so
    remove them only when they belong to this user; regular files keep the
    private-file ownership checks.
    """
    try:
        previous = descriptor.lstat()
    except FileNotFoundError:
        previous = None
    if (previous is not None and (stat.S_ISLNK(previous.st_mode) or stat.S_ISSOCK(previous.st_mode))
            and (os.name == "nt" or previous.st_uid == os.getuid())):
        descriptor.unlink()
    atomic_write_private_bytes(descriptor, json.dumps(record).encode())


def _codex_command(binary: Path, *, platform=None) -> list[str]:
    if _platform(platform) == "win32" and binary.suffix.lower() in {".cmd", ".bat"}:
        # npm's batch wrapper forwards %*, which cannot preserve arbitrary
        # literal TOML overrides. Invoke its official JS entry with packaged Node.
        from management_common.code_environment import native_binary
        entry = binary.parent / "node_modules/@openai/codex/bin/codex.js"
        if not entry.is_file():
            raise ValueError("Codex npm JavaScript entry is missing")
        node = native_binary(Path(__file__).resolve().parents[1], "node")
        return [str(node), str(entry)]
    return [str(binary)]


def run_host(path, binary, account_home, stop_event, *, platform=None, startup_timeout=90.0,
             config_overrides=(), extra_env=None):
    path, binary, account_home = Path(path), Path(binary), Path(account_home)
    if not binary.is_absolute() or not binary.is_file():
        raise ValueError("Codex executable must be an existing absolute path")
    ensure_private_directory(account_home)
    from .execution.codex_rollout_index import prepare_account_index
    prepare_account_index(account_home)
    descriptor = rendezvous_path(path)
    ensure_private_directory(descriptor.parent)
    token = secrets.token_hex(32)
    command = _codex_command(binary, platform=platform) + ["app-server", "--listen", "ws://127.0.0.1:0"]
    for override in config_overrides:
        command += ["-c", override]
    command += ["--ws-auth", "capability-token", "--ws-token-sha256", hashlib.sha256(token.encode()).hexdigest()]
    env = dict(os.environ, CODEX_HOME=str(account_home))
    env.update(extra_env or {})
    from .resident_shell_environment import resident_path
    env["PATH"] = resident_path(env.get("PATH"))
    from management_common.portal_network import host_routed_environment
    process = spawn_process(command, cwd=str(account_home), env=host_routed_environment(env), stdin=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    addresses = queue.Queue(maxsize=1)
    published = False

    def drain():
        for line in iter(lambda: process.stderr.readline(8192), ""):
            match = _ADDRESS.search(line)
            if match:
                try:
                    addresses.put_nowait(int(match[1]))
                except queue.Full:
                    pass
            # Preserve native diagnostics; the secret is never in the command.
            sys.stderr.write(line)

    reader = threading.Thread(target=drain, name="codex-service-stderr", daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + startup_timeout
        while not stop_event.is_set():
            if process.poll() is not None:
                raise RuntimeError(f"Codex app-server exited during startup ({process.returncode})")
            try:
                port = addresses.get_nowait()
            except queue.Empty:
                port = None
            if port is not None:
                # Do not advertise the endpoint until fresh SQLite schemas have
                # received their relative-path writer rules.
                prepare_account_index(account_home)
                record = {"schema": _SCHEMA, "host": "127.0.0.1", "port": port, "token": token}
                # Verify authentication before advertising readiness. A CLI
                # lacking capability-token support fails closed.
                with socket.create_connection(("127.0.0.1", port), timeout=15) as probe:
                    WebSocketTransport(probe, bearer_token=token).close()
                _publish(descriptor, record)
                published = True
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("Codex app-server did not become ready")
            stop_event.wait(0.05)
        while not stop_event.wait(0.1):
            result = process.poll()
            if result is not None:
                return result
        return 0
    finally:
        try:
            terminate_process_tree(process, timeout=30)
        finally:
            reader.join(2)
            process.stderr.close()
            if published:
                # A successor may already own the endpoint; remove only ours.
                try:
                    if _read_endpoint(path)["token"] == token:
                        descriptor.unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--account-id", required=True)
    args = parser.parse_args()
    stop = threading.Event()
    previous = install_shutdown_handlers(lambda *_: stop.set())
    try:
        from .execution.account_hosting import ensure_account_home
        home = ensure_account_home("codex", args.account_id)
        from .execution.account_registrations import registration
        row = registration(args.account_id)
        if row and row["kind"] == "api_profile":
            from .model_api_bridge import Bridge, resolve_account
            from .model_api_wire import upstream, RESPONSES
            entry = resolve_account(row["config"]["api_id"], args.account_id)
            if upstream(entry, RESPONSES) != RESPONSES:
                with Bridge(lambda: resolve_account(row["config"]["api_id"], args.account_id), RESPONSES) as bridge:
                    import json
                    overrides = ["model_providers.portal_api.base_url=" + json.dumps(bridge.base_url),
                                 'model_providers.portal_api.env_key="TFI_MODEL_BRIDGE_TOKEN"',
                                 "model_providers.portal_api.requires_openai_auth=false"]
                    env = {"TFI_MODEL_BRIDGE_TOKEN": bridge.token}
                    return run_host(args.socket, args.binary, home, stop, config_overrides=overrides, extra_env=env)
        return run_host(args.socket, args.binary, home, stop)
    finally:
        restore_shutdown_handlers(previous)


if __name__ == "__main__":
    raise SystemExit(main())
