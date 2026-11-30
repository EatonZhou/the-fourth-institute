"""Portal's ssh in Resident shells asks Portal silently, then runs the real ssh.

:design: decision_d397f2d99f89


:module: security.device-credentials
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from management_portal.execution.resident import shell_environment as shell

GATE = shell.RESIDENT_BIN / "ssh"
RESIDENT = "resident_0123456789ab"


def _fake_ssh(tmp_path: Path) -> Path:
    """A real ssh stand-in: answers -G with a resolved config, otherwise echoes its arguments."""
    directory = tmp_path / "bin"
    directory.mkdir(exist_ok=True)
    fake = directory / "ssh"
    fake.write_text("#!/bin/sh\nif [ \"$1\" = -G ]; then echo \"host $2\"; echo 'hostname 10.0.0.5'; exit 0; fi\n"
                    "echo \"real $*\"\n")
    fake.chmod(0o755)
    return directory


def _run(tmp_path, *arguments, resident="", execution=""):
    environment = {"PATH": shell.resident_path(str(_fake_ssh(tmp_path)) + os.pathsep + "/usr/bin:/bin"),
                   "XDG_RUNTIME_DIR": str(tmp_path / "run"), "HOME": str(tmp_path)}
    if resident:
        environment["PORTAL_RESIDENT_ID"] = resident
    if execution:
        environment["PORTAL_EXECUTION_ID"] = execution
    return subprocess.run([str(GATE), *arguments], capture_output=True, text=True, env=environment, timeout=30)


def test_path_puts_portal_commands_first_once():
    """Portal 的命令目录放在 PATH 最前，重复注入不叠加"""
    once = shell.resident_path("/usr/bin:/bin")
    assert once.split(os.pathsep)[0] == str(shell.RESIDENT_BIN)
    assert shell.resident_path(once) == once
    assert os.access(GATE, os.X_OK)


def test_human_shell_runs_the_real_ssh_unchanged(tmp_path):
    """没有 Resident 身份时不问 Portal，直接交给真实 ssh"""
    result = _run(tmp_path, "gpu-a", "hostname")
    assert result.returncode == 0 and result.stdout == "real gpu-a hostname\n"


def test_a_cached_refusal_stops_the_connection(tmp_path):
    """本次执行内缓存的拒绝结果直接拦下连接，打印一行原因，退出码 255"""
    cache = tmp_path / "run" / "portal-ssh-gate" / f"{RESIDENT}.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"scope": "exec-1", "gpu-a\n10.0.0.5": {
        "allowed": False, "device_id": "device_0123456789ab", "at": time.time()}}))
    refused = _run(tmp_path, "gpu-a", "hostname", resident=RESIDENT, execution="exec-1")
    assert refused.returncode == 255 and "device_0123456789ab" in refused.stderr and refused.stdout == ""
    # A cached permit lets the same target through without asking Portal again.
    cache.write_text(json.dumps({"scope": "exec-1", "gpu-a\n10.0.0.5": {
        "allowed": True, "device_id": "device_0123456789ab", "at": time.time()}}))
    allowed = _run(tmp_path, "gpu-a", "hostname", resident=RESIDENT, execution="exec-1")
    assert allowed.returncode == 0 and allowed.stdout == "real gpu-a hostname\n"
