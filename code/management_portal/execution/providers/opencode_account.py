"""Keep an OpenCode HTTP server alive across session bridges in one account and shell scope."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from management_common.local_ipc import LocalListener
from management_portal.execution.providers.opencode_account_lease import attach, lease
from management_portal.execution.providers.opencode_bridge import OpenCodeServer


def serve(config):
    root = Path(config["account_state"])
    server = OpenCodeServer({**config, "state_dir": str(root), "cwd": str(root)})
    stopped = threading.Event()
    listener = LocalListener(config["account_socket"], replace=True)
    lock = threading.Lock()
    clients = set()
    timer = None

    def stop(*_):
        stopped.set()
        listener.close()
        server.stop()

    def idle():
        with lock:
            if not clients:
                stop()

    def watch(conn):
        nonlocal timer
        try:
            with conn:
                conn.sendall(json.dumps({"host": server.host, "port": server.port, "auth": server.auth}).encode() + b"\n")
                conn.recv(1)
        except OSError:
            pass
        finally:
            with lock:
                clients.discard(conn)
                if not clients and not stopped.is_set():
                    timer = threading.Timer(0 if config.get("session_mcp_host") else 300, idle)
                    timer.daemon = True
                    timer.start()

    def native_exit():
        server.process.wait()
        os._exit(0)
    threading.Thread(target=native_exit, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    print("ready", flush=True)
    while not stopped.is_set():
        conn, _ = listener.accept()
        with lock:
            if timer:
                timer.cancel()
            clients.add(conn)
        threading.Thread(target=watch, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    serve(json.loads(Path(sys.argv[1]).read_text()))
