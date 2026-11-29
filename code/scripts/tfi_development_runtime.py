"""Two Web worktrees on one installed Portal's database and service runtime."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
import uuid

if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.instance_manifest import load, validate
from management_common.code_environment import runtime_python

from management_common.service_components import SHARED, RESTART_TARGETS, DEFAULT_RESTART_COMPONENTS, migration_names
from scripts import instance_services



def configured_root():
    instance = load()
    return instance.root if 'dev' in instance.deployments else None


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temporary.chmod(0o600)
    temporary.replace(path)




def management_env():
    from scripts.tfi_instance_manager import supervisor_environment
    return supervisor_environment()


def control(manifest):
    # Windows installation has start/stop control, but no Worker HUP/USR1
    # handoff or persistent enable policy. Refuse the paired workflow before
    # partially replacing services; standalone installation remains available.
    if instance_services.platform_name() == 'windows':
        raise RuntimeError('Dev/Release activation requires Worker handoff and startup policy; unavailable on Windows')
    return instance_services.controller(manifest)


def configure(root, repo, dev, dev_port, release_port):
    """Register the Release (main) and Dev worktrees as the selected instance's
    deployments, without creating database consumers."""
    from copy import deepcopy
    from management_common.host_instances import replace_manifest
    from scripts.tfi_dev import CODE_DIRECTORY, git, install_push_hook
    instance = load(root)
    main = Path(git(repo, "rev-parse", "--show-toplevel")).resolve()
    dev = Path(dev).resolve()
    install_push_hook(main)
    document = deepcopy(instance.document)
    document['deployments'] = {
        'dev': {'kind': 'dev', 'code_root': str(dev / CODE_DIRECTORY), 'web_port': dev_port},
        'release': {'kind': 'release', 'code_root': str(main / CODE_DIRECTORY), 'web_port': release_port},
    }
    for component in ('dev-web', 'gateway'):
        if component not in document['services']['components']:
            document['services']['components'].append(component)
    for deployment in document['deployments'].values():
        if not (Path(deployment['code_root']) / 'management_portal/asgi.py').is_file():
            raise ValueError('Portal source is missing')
    replace_manifest(validate(instance.root, document), expected=instance.document)
    return document['deployments']


def affected(paths, loaded=None, *, managed=SHARED):
    """Restart only consumers whose running processes imported changed code.

    All Python services, including Web and the gateway, record their imports.
    A missing record cannot prove that a process is unaffected, so that
    component is selected conservatively for Python changes. Files served
    directly (HTML, CSS, JavaScript) do not require process replacement.
    """
    from management_common.loaded_modules import module_name
    changed = {module for path in paths
               if (module := module_name(str(path).removeprefix("code/"))) is not None}
    loaded = loaded or {}
    return [component for component in (*managed, "web", "dev-web", "gateway")
            if changed and (component not in loaded or changed.intersection(loaded[component]))]


def health(port, expected=None):
    last = ""
    for _ in range(90):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                result = json.load(response)
            if result.get("ok") is False:
                raise ValueError("Web health reports not ready")
            for name in ("society_service", "resource_service", "execution_service"):
                service = result.get(name)
                if isinstance(service, dict) and service.get("ok") is False:
                    raise ValueError(name + " reports not ready: " + str(service.get("error", "")))
            if expected and result.get("deployment") != expected:
                raise ValueError("Unexpected Web deployment: " + str(result.get("deployment")))
            return result
        except Exception as exc:
            last = str(exc)
            time.sleep(1)
    raise RuntimeError(last)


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
    command = [str(runtime_python(manifest.code_root())), str(Path(__file__).resolve()), "reload", "--root", str(root),
               "--deployment", deployment]
    for component in components or ():
        command += ["--component", component]
    record = {"unit": "tfi-control-" + request_id.rsplit("-", 1)[1]}
    log = manifest.directory("runtime") / (request_id + ".log")
    if log.is_symlink():
        raise ValueError("Invalid activation control log")
    instance_services.adapter().launch_control_job(
        manifest, record, command,
        {**management_env(), "PORTAL_INSTANCE_ROOT": str(manifest.root)}, log)
    return {"ok": True, "queued": True, "deployment": deployment,
            "request": {"request_id": request_id, "components": list(components or ())}}


def request_activation(root, paths, commit, *, parent_commit=""):
    """Return a receipt before restarting the Web that accepted publication."""
    manifest = load(root)
    request_id = "tfi-pair-publish-" + uuid.uuid4().hex
    request = root / "runtime" / (request_id + ".json")
    receipt = root / "runtime" / (request_id + "-result.json")
    write(request, {"commit": commit, "paths": list(paths), "receipt": str(receipt),
                    "parent_commit": parent_commit, "requested_at": time.time()})
    command = [str(runtime_python(manifest.code_root())), str(Path(__file__).resolve()), "apply", "--root", str(root),
               "--request", str(request)]
    record = {"unit": "tfi-control-" + request_id.rsplit("-", 1)[1]}
    log = manifest.directory("runtime") / (request_id + ".log")
    if log.is_symlink():
        raise ValueError("Invalid activation control log")
    instance_services.adapter().launch_control_job(
        manifest, record, command,
        {**management_env(), "PORTAL_INSTANCE_ROOT": str(manifest.root)}, log)
    return {"queued": True, "request_id": request_id, "receipt": str(receipt)}


def apply_request(root, request):
    from management_common.file_lock import lock_stream
    from scripts import publication_receipts
    with (root / "runtime/development-activation.lock").open("a+") as stream, lock_stream(stream):
        payload = read(request)
        receipt = Path(payload["receipt"])
        managed = publication_receipts.managed_request(root, request, receipt)
        if managed and receipt.exists():
            saved = read(receipt)
            if saved.get("ok") and saved.get("requested_commit") == payload["commit"]:
                request.unlink()
                publication_receipts.rotate(receipt.parent, receipt)
                return saved
        try:
            manifest = load(root)
            current = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=manifest.code_root("release"), text=True).strip()
            try:
                previous = read(root / "runtime/development-activation.json").get("commit")
            except (OSError, ValueError, AttributeError):
                previous = None
            result = activate(root, payload["paths"], current)
            result["requested_commit"] = payload["commit"]
            if result.get("ok") and current != previous:
                result["release_event"] = record_release(root, payload, current)
        except Exception as exc:
            write(receipt, {"ok": False, "error": str(exc), "commit": payload["commit"]})
            if managed:
                publication_receipts.rotate(receipt.parent, receipt)
            raise
        write(receipt, publication_receipts.compact(result))
        if managed:
            if result["ok"]:
                request.unlink()
            publication_receipts.rotate(receipt.parent, receipt)
        return result


def record_release(root, payload, commit):
    """Publish the newly active Release commit to Lineage release-event sources."""
    from management_portal.service_runtime import clean_environment
    try:
        # The activation job runs with the supervisor environment, which
        # carries no database settings; use the installed services' own.
        os.environ["PORTAL_DATABASE_URL"] = clean_environment(load(root))["PORTAL_DATABASE_URL"]
        from management_common.portal_release_events import record
        sequence = record({"status": "completed", "ok": True, "commit": commit, "active_commit": commit,
                           "started_at": payload.get("requested_at") or time.time(), "completed_at": time.time(),
                           "parent_commit": payload.get("parent_commit", ""), "origin": "direct"})
    except Exception as exc:
        # A notification failure does not undo the healthy activation.
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "sequence": sequence}


def worker_health(root):
    try:
        value = read(root / "runtime/worker-health.json")
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def wait_worker_replacement(root, previous_id, *, requested_at, timeout_seconds=270):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        value = worker_health(root)
        current = value.get("current") or {}
        worker_id = current.get("worker_id") if isinstance(current, dict) else None
        updated_at = value.get("updated_at")
        if (value.get("ok") and worker_id and worker_id != previous_id
                and isinstance(updated_at, (int, float)) and updated_at >= requested_at):
            return value
        time.sleep(0.5)
    raise RuntimeError("explicit Worker restart has not activated a new Worker")


def restart(root, deployment, components=None, *, force_worker_restart=True):
    manifest = load(root)
    services = control(manifest)
    worker = None
    for component in restart_components(deployment, components):
        unit = instance_services.unit_name(manifest, component)
        if component == "worker":
            if force_worker_restart:
                current = worker_health(root).get("current") or {}
                previous_id = current.get("worker_id") if isinstance(current, dict) else None
                requested_at = time.time()
                # Explicit restart replaces even the current generation, using
                # the manager's ready/activate/drain handoff. HUP is only reload.
                services.signal(unit, "USR1")
                worker = wait_worker_replacement(root, previous_id, requested_at=requested_at)
            else:
                services.signal(unit, "HUP")
        else:
            services.restart(unit)
    manifest = load(root)
    result = {"ok": True, "deployment": deployment, "web": health(manifest.deployments[deployment]["web_port"], deployment)}
    if worker is not None:
        result["execution_worker"] = worker
    return result


def _run_isa_maintenance(manifest, option):
    code = manifest.service_code('society')
    env = {**management_env(), **manifest.service_environment('society')}
    env['PYTHONPATH'] = str(code)
    subprocess.run([str(runtime_python(code)), '-m',
                    'management_portal.society_service.server', option],
                   cwd=code, env=env, check=True)


def check_isa_name_migration(manifest):
    _run_isa_maintenance(manifest, '--check-isa-name-migration')


def apply_isa_name_migration(manifest):
    """Explicit owner maintenance, only after the activation stop barrier."""
    _run_isa_maintenance(manifest, '--apply-isa-name-migration')




def run_tool_migration(manifest, mode):
    code = manifest.service_code("resource")
    env = {**management_env(), **manifest.service_environment("resource"), "PYTHONPATH": str(code)}
    for module in ("scripts.migrate_builtin_tools", "scripts.migrate_resident_tool_defaults"):
        subprocess.run([str(runtime_python(code)), "-m", module, mode], cwd=code, env=env, check=True)


def activate(root, paths, commit, *, initial=False):
    from management_common import loaded_modules
    from management_common.service_components import FUNCTIONAL_MODULES
    manifest = load(root)
    managed = (*SHARED, *(c for c in FUNCTIONAL_MODULES if c in manifest.document['services']['components']))
    migrations = migration_names(paths, manifest.document["services"]["components"], initial=initial)
    isa_cutover = "isa_names" in migrations
    tool_cutover = "tools" in migrations
    cutover = isa_cutover or tool_cutover
    components = (list((*managed, "web", "dev-web", "gateway")) if cutover
                  else affected(paths, loaded_modules.loaded(loaded_modules.directory(root)), managed=managed))
    # Each incoming migration plans against live data before any service is stopped.
    if isa_cutover:
        check_isa_name_migration(manifest)
    if tool_cutover:
        run_tool_migration(manifest, "--preflight")
    # Code activation never stops PostgreSQL, NATS or provider account services.
    if components:
        manifest.deployment_runtime('release').mkdir(parents=True, exist_ok=True)
        (manifest.deployment_runtime("release") / "generation.env").write_text("PORTAL_BUILD_ID=portal-" + commit[:12] + "\n")
    services = control(manifest)
    selected = []
    for component in components:
        unit = instance_services.unit_name(manifest, component)
        if component in FUNCTIONAL_MODULES:
            state = services.status(unit)
            if state['active'] in {'inactive', 'failed'} and not services.is_enabled(unit):
                continue
        selected.append(component)
    quiesced = []
    if cutover:
        # Validate process-tree shutdown before stopping any writer. A HUP
        # handoff retains old Workers and is unsafe for a persistent cutover.
        for component in selected:
            unit = instance_services.unit_name(manifest, component)
            services.require_stop_barrier(unit)
        for component in reversed(selected):
            unit = instance_services.unit_name(manifest, component)
            services.stop(unit)
            services.require_stopped(unit)
            quiesced.append(component)
        # New Resource serves signed owner reads/projections during cutover.
        # Ingress and all old business writers have already stopped.
        if tool_cutover:
            run_tool_migration(manifest, "--apply")
        services.restart(instance_services.unit_name(manifest, 'resource'))
        if isa_cutover:
            apply_isa_name_migration(manifest)
    completed = []
    for component in selected:
        unit = instance_services.unit_name(manifest, component)
        if component == "resource" and cutover:
            # Retain the exact Resource process used by the maintenance step.
            completed.append(component)
            continue
        if component == "worker" and not cutover:
            # Preserve claimed executions through the manager's handoff protocol.
            services.signal(unit, "HUP")
        else:
            services.restart(unit)
        completed.append(component)
        print(json.dumps({"activated": component}), flush=True)
    for component in ("dev-web", "gateway"):
        services.set_enabled(instance_services.unit_name(manifest, component), True, converge=False)
    checks = {name: health(entry["web_port"], name) for name, entry in manifest.deployments.items()}
    checks["public"] = health(manifest.document["network"]["entry_port"])
    result = {"ok": True, "commit": commit, "components": completed, "quiesced": quiesced, "health": checks}
    write(root / "runtime/development-activation.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("configure", "activate", "reload", "apply"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--dev", type=Path, help="The Dev worktree (default: <repo>-dev, see tfi_dev.py init)")
    parser.add_argument("--dev-port", type=int, default=28401)
    parser.add_argument("--release-port", type=int, default=28400)
    parser.add_argument("--deployment", choices=("dev", "release"), default="dev")
    parser.add_argument("--component", action="append")
    parser.add_argument("--request", type=Path)
    args = parser.parse_args()
    if args.action == "configure":
        dev = args.dev or args.repo.with_name(args.repo.name + "-dev")
        value = configure(args.root, args.repo, dev, args.dev_port, args.release_port)
    elif args.action == "activate":
        manifest = load(args.root)
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=manifest.code_root("release"), text=True).strip()
        value = activate(args.root, [], commit, initial=True)
    elif args.action == "reload":
        value = restart(args.root, args.deployment, args.component)
    else:
        value = apply_request(args.root, args.request)
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
