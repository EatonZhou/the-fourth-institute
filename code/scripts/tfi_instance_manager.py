"""List the host registry and dispatch manifest-owned service operations.

The HTTP process may itself be stopped. Control jobs therefore run outside its
service, using the service owner's environment rather than an instance's HOME.
"""
from __future__ import annotations

import argparse
import contextlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

CODE = Path(__file__).resolve().parents[1]
PLATFORM = CODE.parent
sys.path.insert(0, str(CODE))
sys.dont_write_bytecode = True
from management_common import instance_services
from management_common import host_instances
from management_common.configuration_files import atomic_json
from management_common.code_environment import runtime_python
from management_common.process.runtime import process_alive
from management_common.instance_control_jobs import (
    read_json, supervisor_environment, command, control_path, job_alive, operation,
)


def instance_root(name):
    return host_instances.find(name).root


def state_for(name):
    instance = host_instances.find(name)
    return instance.root, instance


start_blocker = instance_services.start_blocker


def access_urls(instance):
    bind, port = instance.document["network"]["bind"], instance.document["network"]["entry_port"]
    address = ipaddress.ip_address(bind)
    addresses = {bind}
    if address.is_unspecified:
        addresses = set()
        if sys.platform.startswith("linux"):
            # Hostname and default-route discovery miss secondary LAN/VPN
            # interfaces. Read the OS interface list, never the request Host.
            try:
                interfaces = subprocess.run(
                    ["ip", "-j", "address", "show", "up"], check=True,
                    capture_output=True, text=True, timeout=15)
                for interface in json.loads(interfaces.stdout):
                    addresses.update(info["local"] for info in interface.get("addr_info", [])
                                     if info.get("family") in {"inet", "inet6"} and info.get("local"))
            except (OSError, subprocess.SubprocessError, ValueError, TypeError):
                pass  # Keep portable hostname/route discovery if ip is absent.
        for family in (socket.AF_INET, socket.AF_INET6):
            try:
                addresses.update(item[4][0] for item in socket.getaddrinfo(
                    socket.gethostname(), None, family, socket.SOCK_STREAM))
            except OSError:
                pass
        # UDP connect only selects a local route; it does not send a packet.
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))
                addresses.add(probe.getsockname()[0])
        except OSError:
            pass
        addresses = {a for a in addresses if not ipaddress.ip_address(a).is_loopback
                     and not ipaddress.ip_address(a).is_link_local
                     and not ipaddress.ip_address(a).is_unspecified
                     and (bind == "::" or ipaddress.ip_address(a).version == 4)}
    return [f"http://{'[' + a + ']' if ':' in a else a}:{port}/" for a in sorted(addresses)]


def inspect_instance(name, current=""):
    from management_common.instance.manifest import service_configuration_errors
    root, state = state_for(name)
    services = instance_services.status(state)
    errors = service_configuration_errors(state)
    live = [s["active"] in {"active", "activating", "deactivating"} or s["pid"]
            for s in services.values()]
    running = not errors and all(s["active"] == "active" for s in services.values())
    status = "running" if running else "partial" if any(live) else "stopped"
    job = operation(root)
    busy = job and job["status"] in {"queued", "running"}
    blocker = start_blocker(state)
    # The entry is the gateway of paired deployments, otherwise the Release Web.
    entry = "gateway" if "gateway" in services else "web"
    return {"name": name, "status": status, "current": str(root) == current,
            "configuration_errors": errors,
            "can_start": not busy and not blocker and not running,
            "can_stop": not busy and any(live), "start_blocker": blocker,
            "stopped_services": sorted(component for component, s in services.items() if s["active"] != "active")
                                if status == "partial" else [],
            "urls": access_urls(state) if services[entry]["active"] == "active" else [],
            "local_only": ipaddress.ip_address(state.document["network"]["bind"]).is_loopback,
            "operation": job}


def catalog(current=""):
    items = []
    for name in sorted(host_instances.read_registry()):
        try:
            items.append(inspect_instance(name, current))
        except Exception as exc:
            items.append({'name': name, 'status': 'unavailable', 'error': str(exc),
                          'can_start': False, 'can_stop': False, 'urls': []})
    return {'instances': items}


@contextlib.contextmanager
def control_lock(root):
    with host_instances.operation_lock(root, ".portal-control.lock") as acquired:
        if not acquired:
            raise ValueError("Another instance control request is in progress")
        yield


def launch(root, record):
    from management_common.instance.manifest import load
    instance = load(root)
    args = [str(runtime_python(instance.code_root())), str(Path(__file__).resolve()), "_run",
            "--name", instance.name, "--operation-id", record["id"]]
    env = {**supervisor_environment(), "PORTAL_INSTANCE_ROOT": str(instance.root)}
    log = root / "runtime/portal-control.log"
    if log.is_symlink():
        raise ValueError("Invalid instance control log")
    instance_services.adapter().launch_control_job(instance, record, args, env, log)


def enqueue(action, name, *, offline=False):
    if action not in {"start", "stop", "update-code"}:
        raise ValueError("Only start, stop and update-code are supported")
    if offline and action != 'update-code':
        raise ValueError('Offline applies only to code updates')
    root, state = state_for(name)
    with control_lock(root):
        prior = operation(root)
        if prior and prior["status"] in {"queued", "running"}:
            raise ValueError("An operation is already running for this instance")
        # Serialize acceptance with configuration and lifecycle operations.
        with instance_services.configuration_lock(root):
            pass
        if action == "start" and start_blocker(state):
            raise ValueError(start_blocker(state))
        identifier = uuid.uuid4().hex
        record = {"id": identifier, "unit": f"tfi-control-{identifier}",
                  "action": action, "status": "queued", "created_at": time.time()}
        if action == 'update-code':
            record['offline'] = offline
        atomic_json(control_path(root), record)
        try:
            launch(root, record)
            atomic_json(control_path(root), record)
        except Exception:
            record.update(status="failed", error="Unable to launch the independent instance controller")
            atomic_json(control_path(root), record)
            raise
    return {"name": name, "operation": record}


def execute(name, identifier):
    started = time.monotonic()
    # Allow the web server to deliver its response before stopping itself.
    time.sleep(2)
    root, _ = state_for(name)
    with control_lock(root):
        record = read_json(control_path(root))
        if record["id"] != identifier or record["status"] != "queued":
            raise ValueError("Instance operation no longer matches")
        record.update(status="running", pid=os.getpid())
        atomic_json(control_path(root), record)
    try:
        if record['action'] == 'update-code':
            # Independent native job survives stopping the AMA/provider that
            # requested it. Use the same updater under the same instance lock.
            from management_common.instance.manifest import load
            from scripts.tfi_release_install import update_code
            with control_lock(root):
                receipt = update_code(load(root), offline=record.get('offline', False))
            record['update_id'] = receipt['id']
            record['update_receipt'] = str(root / 'runtime' / 'update-code.json')
        elif record["action"] == "stop" and sys.platform.startswith("linux"):
            # The response-delivery delay above is part of the same 20 s
            # budget, not another grace period before shutdown starts.
            from management_common.tfi_shutdown import SHUTDOWN_SECONDS
            remaining = SHUTDOWN_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                raise TimeoutError("Instance shutdown deadline elapsed before dispatch")
            instance_services.lifecycle("stop", root, shutdown_timeout=remaining)
        else:
            instance_services.lifecycle(record["action"], root)
        record.update(status="completed")
    except Exception as exc:
        record.update(status="failed", error=str(exc))
    record["finished_at"] = time.time()
    atomic_json(control_path(root), record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "start", "stop", "update-code", "_run"))
    parser.add_argument("--name")
    parser.add_argument("--current", default="")
    parser.add_argument("--operation-id")
    parser.add_argument("--offline", action='store_true')
    args = parser.parse_args()
    try:
        result = (catalog(args.current) if args.action == "list" else
                  execute(args.name, args.operation_id) if args.action == "_run" else
                  enqueue(args.action, args.name, offline=args.offline))
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
