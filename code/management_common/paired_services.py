"""Status and asynchronous restart requests for paired deployments."""
import json
from typing import Any
from pathlib import Path
import urllib.request
import uuid
from management_common.background_observation import BackgroundObservation
from management_common import instance_services
from management_common.code_environment import runtime_python
from management_common.instance.manifest import load
from management_common.instance_control_jobs import supervisor_environment
from management_common.service.components import SHARED, RESTART_TARGETS, DEFAULT_RESTART_COMPONENTS


def configured_root():
    instance = load()
    return instance.root if instance.development_enabled else None


def status(root, deployment="all"):
    manifest = load(root)
    names = tuple(manifest.deployments) if deployment == 'all' else (deployment,)
    states = []
    for name in names:
        entry = manifest.deployments[name]
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{entry['web_port']}/api/health", timeout=3) as response:
                web = json.load(response)
            ok = web.get('ok') is not False and web.get('deployment') == name
        except Exception as exc:
            web, ok = {'error': str(exc)}, False
        states.append({'deployment': name, 'ok': ok, 'runtime_ok': ok, 'web': web,
                       'source': entry['code_root'], 'shared_source': str(manifest.code_root()),
                       'shared_services': [manifest.service_name(c) + '.service' for c in SHARED]})
    return states[0] if deployment != 'all' else {'ok': all(row['ok'] for row in states), 'deployments': states}


def restart_components(deployment, components=None):
    if deployment not in ("dev", "release"):
        raise ValueError("Unknown Web deployment: " + deployment)
    mapping = {**RESTART_TARGETS, "web": "dev-web" if deployment == "dev" else "web"}
    requested = list(components or DEFAULT_RESTART_COMPONENTS)
    if set(requested) - set(mapping):
        raise ValueError("Unknown restart components")
    return list(dict.fromkeys(mapping[c] for c in requested))


def request_restart(root, deployment, components=None):
    """Run outside the requesting Web cgroup so its restart cannot kill the job."""
    restart_components(deployment, components)  # Validate before accepting the job.
    manifest = load(root)
    request_id = "tfi-pair-restart-" + uuid.uuid4().hex
    command = [str(runtime_python(manifest.code_root())), str(Path(__file__).resolve().parents[1] / "scripts/tfi_development_runtime.py"), "reload", "--root", str(root),
               "--deployment", deployment]
    for component in components or ():
        command += ["--component", component]
    record = {"unit": "tfi-control-" + request_id.rsplit("-", 1)[1]}
    log = manifest.directory("runtime") / (request_id + ".log")
    if log.is_symlink():
        raise ValueError("Invalid activation control log")
    instance_services.adapter().launch_control_job(
        manifest, record, command,
        {**supervisor_environment(), "PORTAL_INSTANCE_ROOT": str(manifest.root)}, log)
    return {"ok": True, "queued": True, "deployment": deployment,
            "request": {"request_id": request_id, "components": list(components or ())}}


_health = BackgroundObservation("deployment-health", ttl=2)


def deployment_status(deployment: str='all') -> dict[str, Any]:
    root = configured_root()
    if root:
        return _health.read((root, deployment), lambda: status(root, deployment),
                            cold={"status": "loading", "ok": None},
                            failed={"status": "unavailable", "ok": False, "error": "无法读取部署状态"})
    return {'ok': False, 'supported': False, 'reason': 'Standalone TFI instances use install_tfi_release status/cleanup; source Dev/Release service management is unavailable'}
