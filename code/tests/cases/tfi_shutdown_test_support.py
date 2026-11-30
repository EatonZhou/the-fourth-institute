"""Shared test fixtures for tfi shutdown."""

from pathlib import Path
import sys
import time
from management_common import tfi_shutdown as shutdown


def _check_ordered_shutdown(tmp_path, env, units, control, runner):
    prefix = units[0].removesuffix("-execution.service")
    try:
        for index, unit in enumerate(units):
            marker = tmp_path / f"ready-{index}"
            program = ("import os,signal,time; from pathlib import Path; "
                       "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                       f"Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(90)")
            args = ["systemd-run", "--user", "--collect", "--unit=" + unit,
                    "--property=TimeoutStopSec=270", "--property=KillMode=control-group"]
            if index:
                args += ["--property=After=" + units[index - 1]]
            control(*args, sys.executable, "-c", program)
            deadline = time.monotonic() + 4
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert marker.exists(), "Isolated fixture process did not start"
        started = time.monotonic()
        result = shutdown.stop_units(prefix, timeout=2, env=env, runner=runner, registered_units=units)
        assert result["ok"] and set(result["forced"]) == set(units)
        assert time.monotonic() - started < 2
        for marker in tmp_path.glob("ready-*"):
            stat = Path("/proc") / marker.read_text() / "stat"
            assert not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"
    finally:
        control("systemctl", "--user", "kill", "--kill-whom=all", "--signal=SIGKILL", *units, check=False)
        control("systemctl", "--user", "stop", "--no-block", *units, check=False)
        control("systemctl", "--user", "reset-failed", *units, check=False)
