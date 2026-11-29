"""Resume and schedule instance-owned Provider activation jobs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import psycopg
import json
import select
import socket
import subprocess
import time
from management_common.postgres_notifications import notifications
from management_common.instance_manifest import load
from management_common.code_environment import runtime_python
from .provider_activation import RECONCILE_SECONDS, pending_update_listener
from .provider_updates import (ACTIVATION_WAIT_SECONDS, activate_pending_provider, pending_activation_failures,
                               pending_provider_updates, runtimes, wait_for_installation_unlock)


def _watch_pending() -> int:
    deadline = time.monotonic() + ACTIVATION_WAIT_SECONDS
    active = {}
    failed = {}
    reader, writer = socket.socketpair()
    with reader, writer, ExitStack() as subscriptions, ThreadPoolExecutor(
        max_workers=max(1, len(runtimes())), thread_name_prefix="provider-activation",
    ) as pool:
        listener = None
        while True:
            if listener is None:
                try:
                    listener = subscriptions.enter_context(pending_update_listener())
                    failed = pending_activation_failures()
                except psycopg.OperationalError:
                    if time.monotonic() >= deadline:
                        return 2
                    time.sleep(min(1, max(0, deadline - time.monotonic())))
                    continue
            for provider, (path, future) in list(active.items()):
                if future.done():
                    result = future.result()
                    print(json.dumps({"provider": provider, **result}, ensure_ascii=False), flush=True)
                    del active[provider]
                    if result["status"] not in {"activated", "superseded"}:
                        failed[provider] = path

            pending = pending_provider_updates()
            if pending is None:
                if not wait_for_installation_unlock(deadline):
                    return 2
                continue
            if time.monotonic() >= deadline:
                return 2 if active or pending else 0
            for provider, path in pending.items():
                if provider not in active and failed.get(provider) != path:
                    future = pool.submit(activate_pending_provider, provider, path, deadline)
                    active[provider] = (path, future)
                    future.add_done_callback(lambda _: writer.sendall(b"x"))
            if not active:
                return 1 if pending else 0

            # A missed notice can delay re-reading the local candidate list
            # by at most one reconciliation interval while work is pending.
            timeout = min(RECONCILE_SECONDS, max(0, deadline - time.monotonic()))
            try:
                ready, _, _ = select.select([listener, reader], [], [], timeout)
                if not ready:
                    failed = pending_activation_failures()
                if reader in ready:
                    reader.recv(4096)
                if listener in ready:
                    with notifications(listener, timeout=0) as changes:
                        for notice in changes:
                            for provider in json.loads(notice.payload):
                                failed.pop(provider, None)
            except psycopg.OperationalError:
                subscriptions.close()
                listener = None  # Subscribe again before reading the durable queue.


def _start_job(mode: str) -> str:
    """Run updates outside account services, as an instance-owned job."""
    from management_common.instance_services import job_unit
    from management_common.tfi_shutdown import verify_job
    instance = load()
    unit = job_unit(instance, "provider-activation")
    verify_job(unit, instance.root)
    active = subprocess.run(("systemctl", "--user", "is-active", "--quiet", unit), check=False)
    if active.returncode == 0:
        return unit
    subprocess.run(
        ("systemd-run", "--user", "--collect", f"--unit={unit}",
         '--setenv=PORTAL_INSTANCE_ROOT=' + str(instance.root),
         str(runtime_python(instance.code_root())), str(instance.code_root() / 'scripts/update_provider_runtimes.py'), mode),
        check=True, capture_output=True, text=True,
    )
    return unit
