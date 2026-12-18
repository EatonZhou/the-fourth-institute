"""Portal's ssh in Resident shells asks Portal silently, then runs the real ssh.

:design: decision_d397f2d99f89


:module: security.device-credentials
"""
from __future__ import annotations

import runpy
import os
import subprocess
import pytest
from pathlib import Path

from management_portal.execution.resident import shell_environment as shell

GATE = shell.RESIDENT_BIN / "ssh"
RESIDENT = "resident_0123456789ab"


def _fake_ssh(tmp_path: Path) -> Path:
    """A real ssh stand-in: answers -G with a resolved config, otherwise echoes its arguments."""
    directory = tmp_path / "bin"
    directory.mkdir(exist_ok=True)
    fake = directory / "ssh"
    fake.write_text("#!/bin/sh\nif [ \"$1\" = -G ]; then echo \"host $2\"; echo 'hostname 10.0.0.5'; echo 'port 23173'; exit 0; fi\n"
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


def test_connection_uses_current_permission_and_target_port(tmp_path, monkeypatch):
    gate = runpy.run_path(str(GATE))["main"]
    monkeypatch.setenv("PORTAL_RESIDENT_ID", RESIDENT)
    monkeypatch.setenv("PATH", str(_fake_ssh(tmp_path)) + os.pathsep + "/usr/bin:/bin")
    monkeypatch.setattr("sys.argv", [str(GATE), "gpu-a", "hostname"])
    opened = []
    monkeypatch.setattr(os, "execv", lambda path, args: opened.append(args))
    decisions = iter([True, False])
    seen = []

    def decide(*args):
        seen.append(args)
        return {"allowed": next(decisions)}

    monkeypatch.setitem(gate.__globals__, "decide", decide)
    gate()
    for _ in range(2):  # revoked, then no response
        with pytest.raises(SystemExit) as error:
            gate()
        assert error.value.code == 255
    assert seen == [(RESIDENT, "gpu-a", "10.0.0.5", 23173)] * 3
    assert len(opened) == 1
