"""Connect a session bridge to its account host, starting the host on demand."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading

from management_common.file.lock import lock_stream
from management_common.local_ipc import connect_local
from management_common.process.runtime import spawn_process, terminate_process_tree


def lease(config):
    path = Path(config["account_socket"])
    directory = Path(config["account_state"])
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "launch.lock").open("a+") as lock, lock_stream(lock):
        try:
            return attach(path)
        except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError):
            pass
        with (directory / "runtime.log").open("ab") as log:
            process = spawn_process([sys.executable, "-I", str(Path(__file__).with_name("opencode_account.py")), str(Path(config["state_dir"]) / "launch.json")],
                                    cwd=directory, env=dict(os.environ), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=log, kill_on_owner_exit=False)
        ready = threading.Event()
        result = []

        def read_ready():
            with process.stdout as stream:
                result.append(stream.readline(32))
            ready.set()

        threading.Thread(target=read_ready, daemon=True).start()
        try:
            if not ready.wait(90):
                raise TimeoutError("OpenCode account host startup timed out")
            if result != [b"ready\n"]:
                raise RuntimeError("OpenCode account host exited during startup")
            return attach(path)
        except BaseException:
            terminate_process_tree(process, force=True)
            raise


def attach(path):
    connection = connect_local(path)
    try:
        connection.settimeout(15)
        with connection.makefile("rb") as stream:
            frame = stream.readline(2048)
        if not frame:
            raise ConnectionResetError("OpenCode account host closed during admission")
        address = json.loads(frame)
        connection.settimeout(None)
        return connection, address
    except BaseException:
        connection.close()
        raise
