"""Instance management job requests and status."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from management_common.background_observation import BackgroundObservation
from management_common.process.runtime import process_alive


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def supervisor_environment():
    """Never carry another instance's DB, HOME, sockets or service registry."""
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
                            "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432", "LANG", "TMP", "TEMP"}}
    if os.name == "nt":
        import ctypes
        def folder(identifier):
            buffer = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.shell32.SHGetFolderPathW(None, identifier, None, 0, buffer):
                raise RuntimeError("Cannot locate the service owner's Windows profile")
            return buffer.value
        env.update(USERPROFILE=folder(40), HOME=folder(40), LOCALAPPDATA=folder(28),
                   APPDATA=folder(26))
    else:
        import pwd
        owner = pwd.getpwuid(os.getuid())
        env.update(HOME=owner.pw_dir, USER=owner.pw_name, LOGNAME=owner.pw_name)
        if sys.platform.startswith("linux"):
            env.update(XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}",
                       DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


_instances = BackgroundObservation("portal-instance-list", ttl=2)


def command(action, *, name=None, current=""):
    args = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/tfi_instance_manager.py"), action]
    if name is not None:
        args += ["--name", name]
    if current:
        args += ["--current", current]
    def execute():
        return _controller_result(args, 'Instance controller returned no valid result', 'Instance operation failed')

    if action == "list":
        return _instances.read(current, execute, cold={"status": "loading", "instances": []},
                               failed={"status": "unavailable", "instances": [], "error": "无法读取实例状态"})
    return execute()


def submit_area_move(name: str, area: str, target: str) -> dict:
    script = Path(__file__).resolve().parents[1] / 'scripts/tfi_move_area.py'
    args = [sys.executable, str(script), 'submit', '--name', name, '--area', area, '--target', target]
    return _controller_result(args, 'Area move controller returned no valid result', 'Area move failed')


def _controller_result(args, invalid_result, failure):
    result = subprocess.run(args, env=supervisor_environment(), capture_output=True,
                            text=True, encoding="utf-8", timeout=135)
    try:
        value = json.loads(result.stdout)
    except ValueError:
        raise RuntimeError(invalid_result) from None
    if result.returncode:
        raise ValueError(value.get("error", failure))
    return value


def control_path(root, *, create=True):
    runtime = root / "runtime"
    if runtime.is_symlink():
        raise ValueError("Instance runtime cannot be a symlink")
    if create:
        runtime.mkdir(exist_ok=True, mode=0o700)
    path = runtime / "portal-control.json"
    if path.is_symlink():
        raise ValueError("Invalid instance control record")
    return path


def job_alive(record):
    if sys.platform.startswith("linux"):
        check = subprocess.run(
            ["systemctl", "--user", "show", record["unit"], "-p", "ActiveState", "--value"],
            capture_output=True, text=True, timeout=15)
        if check.returncode:
            raise RuntimeError("Cannot query instance control job")
        return check.stdout.strip() in {"active", "activating", "deactivating"}
    if sys.platform == "darwin":
        check = subprocess.run(["launchctl", "list", record["unit"]],
                               capture_output=True, text=True, timeout=15)
        return check.returncode == 0 and '"PID"' in check.stdout
    return process_alive(int(record.get("pid") or 0))


_liveness = BackgroundObservation("instance-operation-status", ttl=2)


def _operation_record(root):
    try:
        return read_json(control_path(root, create=False))
    except FileNotFoundError:
        return None


def read_operation(root):
    record = _operation_record(root)
    if not record or record["status"] not in {"queued", "running"} or time.time() - record["created_at"] <= 30:
        return record
    key = (root, record["created_at"], record.get("unit"), record.get("pid"))
    alive = _liveness.read(key, lambda: job_alive(record), cold=None, failed=None)
    if alive is False:
        return {**record, "status": "failed", "error": "Instance control job was interrupted"}
    return record


def operation(root):
    record = _operation_record(root)
    if record is None:
        return None
    if record["status"] in {"queued", "running"}:
        if not job_alive(record) and time.time() - record["created_at"] > 30:
            return {**record, "status": "failed", "error": "Instance control job was interrupted"}
    return record
