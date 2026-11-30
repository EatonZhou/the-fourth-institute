"""Run the shutdown contract against a disposable Linux user manager."""
import json
import os
from pathlib import Path
import stat
import socket
import subprocess
import sys
import time
import uuid

BUS = "unix:path=/run/user/0/bus"
NAMESPACES = ("user", "mnt", "pid", "net", "cgroup")


def _namespaces(pid):
    return {name: os.readlink(f"/proc/{pid}/ns/{name}") for name in NAMESPACES}


def run_isolated(evidence_dir):
    if endpoint := os.environ.get("PORTAL_TEST_SYSTEMD_SOCKET"):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(55)
            conn.connect(endpoint)
            with conn.makefile("rwb") as stream:
                stream.write(os.environ["PORTAL_TEST_SYSTEMD_NONCE"].encode() + b"\n")
                stream.flush()
                transcript = json.loads(stream.readline(1048576))
    else:
        transcript = run_scope()
    (evidence_dir / "systemd-isolation.log").write_text(transcript["log"])
    assert transcript["scope_state"] == "inactive", transcript
    assert transcript["exit"] == 0, transcript["log"]
    print(transcript["log"], end="")


def run_scope():
    from scripts.tfi_instance_manager import supervisor_environment

    supervisor = supervisor_environment()
    control_env = {**os.environ, **{k: supervisor[k] for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")}}
    scope = "tfi-stop-test-" + uuid.uuid4().hex + ".scope"
    namespaces = json.dumps(_namespaces("self"))
    launcher = [sys.executable, "-B", "-m", 'tests.core.systemd_shutdown_isolation']
    argv = ["systemd-run", "--user", "--scope", "--quiet", "--unit=" + scope,
            "--property=Delegate=yes", "--", *launcher, "outer", scope, namespaces]
    result = subprocess.run(argv, env=control_env, text=True, capture_output=True, timeout=50, check=False)
    settled = subprocess.run(["systemctl", "--user", "show", scope, "--property=ActiveState", "--value"],
                             env=control_env, text=True, capture_output=True, timeout=5, check=False)
    state = settled.stdout.strip()
    return {"scope_state": state, "exit": result.returncode,
            "log": result.stdout + result.stderr + f"{scope}: {state}\n"}


def outer(scope, host_namespaces):
    group = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
                 if line.startswith("0::"))
    if Path(group).name != scope:
        raise RuntimeError("The runner must be in its own delegated scope")
    cgroup = Path("/sys/fs/cgroup") / group.lstrip("/")
    assert cgroup.is_dir()
    argv = ["bwrap", "--unshare-user", "--uid", "0", "--gid", "0", "--unshare-pid",
            "--unshare-cgroup", "--unshare-uts", "--unshare-ipc", "--unshare-net",
            "--die-with-parent", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/run", "--tmpfs", "/tmp", "--bind", str(cgroup), "/sys/fs/cgroup",
            "--", sys.executable, "-B", "-m", 'tests.core.systemd_shutdown_isolation', "inner", scope, host_namespaces]
    os.execvp(argv[0], argv)


def inner(scope, host_namespaces):
    from scripts.tfi_instance_manager import supervisor_environment
    from tests.support.tfi_shutdown_test_support import _check_ordered_shutdown

    isolated = _namespaces("self")
    if os.getuid() != 0 or any(isolated[k] == v for k, v in json.loads(host_namespaces).items()):
        raise RuntimeError("The shutdown fixture requires independent Linux namespaces")
    if not any(line.split()[4] == "/run" and " - tmpfs " in line
               for line in Path("/proc/self/mountinfo").read_text().splitlines()):
        raise RuntimeError("The shutdown fixture requires a private /run")
    runtime = Path("/run/user/0")
    runtime.mkdir(parents=True, mode=0o700)
    Path("/run/systemd/system").mkdir(parents=True)
    runtime_config_root = Path("/tmp/test-user-config")
    runtime_config_root.mkdir()
    env = {**supervisor_environment(), "XDG_CONFIG_HOME": str(runtime_config_root/"config"),
           "XDG_DATA_HOME": str(runtime_config_root/"data"), "SYSTEMD_UNIT_PATH": "/usr/lib/systemd/user",
           "SYSTEMD_LOG_LEVEL": "warning"}
    if env["DBUS_SESSION_BUS_ADDRESS"] != BUS or (runtime/"bus").exists():
        raise RuntimeError("Refusing to reuse an existing systemd bus")
    with subprocess.Popen(["dbus-daemon","--session","--nofork","--address="+BUS],env=env) as bus:
        try:
            deadline = time.monotonic() + 5
            while not (runtime/"bus").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            bus_file = runtime / "bus"
            assert stat.S_ISSOCK(bus_file.stat().st_mode)
            with subprocess.Popen(["/usr/lib/systemd/systemd","--user"],env=env) as manager:
                try:
                    deadline = time.monotonic() + 5
                    lookup = ["busctl","--address="+BUS,"call","org.freedesktop.DBus","/org/freedesktop/DBus",
                              "org.freedesktop.DBus","GetConnectionUnixProcessID","s","org.freedesktop.systemd1"]
                    while True:
                        found = subprocess.run(lookup,env=env,capture_output=True,text=True,timeout=2)
                        if found.returncode == 0:
                            if int(found.stdout.split()[1]) != manager.pid:
                                raise RuntimeError("The test bus is owned by a different systemd manager")
                            break
                        assert manager.poll() is None and time.monotonic() < deadline, found.stderr
                        time.sleep(0.05)
                    if (_namespaces(manager.pid) != isolated or
                            Path(f"/proc/{manager.pid}/exe").resolve() != Path("/usr/lib/systemd/systemd").resolve()):
                        raise RuntimeError("Manager identity does not match the isolated test process")
                    print(json.dumps({"scope":scope,"namespace_ids":isolated,"manager_pid":manager.pid,
                                      "bus_manager_pid":int(found.stdout.split()[1]),"bus":BUS}),flush=True)
                    prefix = scope.removesuffix(".scope")
                    units = [f"{prefix}-{name}.service" for name in ("execution","worker","web")]

                    def runner(argv, **options):
                        verb = argv[2]
                        if verb in {"stop", "kill", "reset-failed"}:
                            targets = [word for word in argv[3:] if not word.startswith("--")]
                            assert targets and set(targets) <= set(units)
                            assert all(word in {"--no-block","--kill-whom=all","--signal=SIGKILL"}
                                       for word in argv[3:] if word.startswith("--"))
                        else:
                            assert verb in {"show","list-units"}
                        assert argv[:2] == ["systemctl","--user"] and options.get("env") is env
                        return subprocess.run(argv, **options)

                    def control(*argv, check=True):
                        assert argv[0] in {"systemctl","systemd-run"}
                        opts = dict(env=env,text=True,capture_output=True,timeout=5,check=check)
                        if argv[0] == "systemctl":
                            return runner(list(argv), **opts)
                        assert sum(word.startswith("--unit=") for word in argv) == 1
                        assert any("--unit="+unit in argv for unit in units)
                        return subprocess.run(argv, **opts)

                    _check_ordered_shutdown(Path("/tmp"), env, units, control, runner)
                finally:
                    subprocess.run(["systemctl","--user","exit"],env=env,timeout=5,check=False)
                    if manager.poll() is None:
                        manager.terminate()
        finally:
            if bus.poll() is None:
                bus.terminate()


if __name__ == "__main__":
    action, scope, namespaces = sys.argv[1:]
    if action == "outer":
        outer(scope, namespaces)
    else:
        assert action == "inner"
        inner(scope, namespaces)
