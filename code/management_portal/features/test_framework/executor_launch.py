"""Start an independent Test process without loading its execution or record logic."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading

from management_common.process import runtime as process_runtime
from management_common.runtime_configuration import configuration, launch_environment
from .catalog import ROOT
from .paths import instance_name


UNIT_PREFIX = "tfi-testrun-"

SECRET_NAME = re.compile(r"DATABASE_URL|TOKEN|SECRET|PASSWORD|_KEY\b")


def unit_name(run_id: str) -> str:
    return UNIT_PREFIX + run_id.removeprefix("testrun_")


def postgres_environment_file() -> str:
    from management_common.postgres.configuration import postgres_env_file
    return str(postgres_env_file())


def unit_environment(*, tau: bool) -> dict[str, str]:
    """The environment of an executor unit; it never carries a secret.

    A TAU Campaign gets the Portal service routing and test settings of the
    launching process; the unit reads the database URL from the PostgreSQL
    environment file, so the URL never appears in a command line.
    """
    environment = {
        **launch_environment(configuration().manifest, ""),
        "PORTAL_DEPLOYMENT": instance_name(),
        **{
            key: os.environ[key]
            for key in ("PATH", "PLAYWRIGHT_BROWSERS_PATH")
            if os.environ.get(key)
        },
    }
    for key in ("PORTAL_TEST_STORAGE_STATE", "PORTAL_TEST_MAX_CONCURRENCY"):
        environment[key] = str(configuration().option(key))
    if tau:
        # Browser binaries and the local profile belong to this instance's
        # installation, not to the systemd user manager's default HOME/cache.
        for key in ("HOME",):
            if os.environ.get(key):
                environment[key] = os.environ[key]
        environment.update(dict(configuration().options))
    return environment


def launch_unit(run_id: str, state_root: Path, *, tau: bool = False) -> None:
    """Start one executor outside the Web process's lifecycle."""
    if sys.platform == "win32":
        launch(run_id, state_root, tau=tau)
        return
    command = [
        "systemd-run", "--user", "--collect", "--quiet", f"--unit={unit_name(run_id)}",
        # Tests yield to Portal under contention instead of sharing CPU equally.
        "--property=CPUWeight=20", "--property=IOWeight=20", "--nice=10",
        "--property=TasksMax=4096", "--property=KillMode=control-group", "--property=TimeoutStopSec=15",
        # A TAU Campaign lasts as long as its cases; a local run is bounded.
        "--property=RuntimeMaxSec=" + ("infinity" if tau else "28800"),
        *(["--property=EnvironmentFile=" + postgres_environment_file()] if tau else []),
        f"--working-directory={ROOT}",
        *(f"--setenv={key}={value}" for key, value in unit_environment(tau=tau).items()),
        sys.executable, "-m", 'management_portal.features.test_framework.executor', "--state-root", str(state_root), run_id,
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
    if result.returncode:
        raise RuntimeError("测试执行单元启动失败：" + (result.stderr or result.stdout)[-2000:])


def run_directory(state_root: Path, run_id: str) -> Path:
    if not re.fullmatch(r"testrun_[0-9a-f]{16}", run_id):
        raise ValueError("Invalid Test run identity")
    directory = state_root.resolve() / "run-artifacts" / run_id
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def executor_command(run_id: str, state_root: Path) -> list[str]:
    return [sys.executable, "-m", "management_portal.features.test_framework.native_executor", "--state-root", str(state_root.resolve()), run_id]


def executor_environment(state_root: Path, *, tau: bool) -> dict[str, str]:
    # Keep the native runtime's user profile, DLL and executable resolution;
    # never inherit unrelated Provider credentials from the Web environment.
    names = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
             "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA", "HOME"}
    environment = {key: value for key, value in os.environ.items() if key.upper() in names}
    environment.update(unit_environment(tau=tau))
    environment.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    if tau:
        from management_common.portal_native_service_child import load_environment_files

        filename = postgres_environment_file()
        if not Path(filename).is_file():
            raise FileNotFoundError("TAU PostgreSQL environment file is missing")
        environment = load_environment_files([filename], environment)
    return environment


def launch(run_id: str, state_root: Path, *, tau: bool) -> None:
    directory = run_directory(state_root, run_id)
    environment = executor_environment(state_root, tau=tau)
    # The child acknowledges its lifetime lock, then redirects output to its
    # own log. Web may exit immediately afterwards without owning this tree.
    with (directory / "executor.log").open("ab") as log:
        os.chmod(log.name, 0o600)
        process = process_runtime.spawn_process(
            executor_command(run_id, state_root), cwd=ROOT, env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
            creationflags=0x08000000 | 0x00004000,  # NO_WINDOW | BELOW_NORMAL_PRIORITY
            kill_on_owner_exit=False,
        )
    acknowledgements: queue.Queue[bytes] = queue.Queue()

    def receive() -> None:
        try:
            acknowledgements.put(process.stdout.readline())
        finally:
            process.stdout.close()

    threading.Thread(target=receive, daemon=True, name="test-executor-launch").start()
    try:
        acknowledgement = acknowledgements.get(timeout=30)
        if acknowledgement not in {b"ready\n", b"busy\n"}:
            raise RuntimeError("Windows 测试执行器未能启动；请查看本次运行的 executor.log")
    except BaseException:
        process_runtime.terminate_process_tree(process, timeout=3, force=True)
        raise
    # Reap the process while Web is alive. Dropping the handle on Web exit is
    # safe: this independent Job deliberately has no kill-on-close flag.
    threading.Thread(target=process.wait, daemon=True, name="test-executor-reaper").start()
