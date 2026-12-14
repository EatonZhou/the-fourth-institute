from __future__ import annotations
from management_common.runtime_configuration import configuration, configure_process

import argparse
import copy
import json
from functools import partial
import logging
import os
import socket
import socketserver
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from management_common import loaded_modules
from management_common.instance.manifest import load as load_instance
from management_common.operation.errors import failure_payload

from .providers.ai_provider_registry import AIProviderRegistry, shared_ai_provider_registry
from .config import (
    execution_service_socket,
)
from .agent_data.data_store import AgentDataStore, get_agent_data_store
from .accounts.accounts import default_execution_accounts
from .contracts import (
    TERMINAL_STATUSES,
    ExecutionInputControl,
    ExecutionTurnSettingsControl,
    ExecutionRequest,
    ExecutionServiceHealth,
    ExecutionSnapshot,
)
from .service_client import (
    ExecutionService as ExecutionService, ExecutionWaitTimeout as ExecutionWaitTimeout,
    get_execution_service as get_execution_service,
)
from .scheduler.service import Scheduler
from .service_rpc import RPC_HANDLERS
from .session.manager import SessionManager
from .transport import (
    CONTROL_REQUEST_TIMEOUT_SECONDS,
    ExecutionServiceClient,
    ExecutionServiceUnavailable,
    ExecutionResponseUnknown,
)
from management_portal.notifications import (
    get_notification_publisher,
    notification_subject,
)
from management_portal.execution.event_projection import (
    append_execution_activity,
    execution_activity_path,
)


TERMINAL_EXECUTION_RETENTION_SECONDS = 24 * 60 * 60
TERMINAL_CLEANUP_INTERVAL_SECONDS = 60
TERMINAL_CLEANUP_BATCH = 512
EXECUTION_MAINTENANCE_INTERVAL_SECONDS = 5.0
# Turns a Provider takes on its own are counted from its own records
# (``AgentProvider.self_started_usage``, e.g. Claude Code's transcripts).
SELF_STARTED_USAGE_INTERVAL_SECONDS = 60.0
LOGGER = logging.getLogger(__name__)


class ExecutionPreparation:
    """Resolve technical execution routing before work enters the queue."""

    def __init__(
        self,
        *,
        account_registry=None,
        session_manager: SessionManager | None = None,
        provider_registry: AIProviderRegistry | None = None,
        accounts=None,
    ) -> None:
        self.provider_registry = provider_registry or shared_ai_provider_registry
        self.accounts = accounts or default_execution_accounts(account_registry=account_registry, provider_registry=self.provider_registry)
        self._session_manager_instance = session_manager
        self._lock = threading.RLock()

    def _session_manager(self) -> SessionManager:
        with self._lock:
            manager = self._session_manager_instance
            if manager is None:
                manager = SessionManager()
                self._session_manager_instance = manager
            return manager

    def prepare(self, request: ExecutionRequest) -> ExecutionRequest:
        request.validate()
        if request.service_type != "agent_session":
            return request
        # Normalize an explicitly supplied alias without selecting an account.
        if request.session.backend_route_id:
            incoming = self.accounts.resolve(request.provider, request.session.backend_route_id, request.runtime_options, bound=True)
            if incoming and incoming.route_id != request.session.backend_route_id:
                request = replace(request, session=replace(request.session, backend_route_id=incoming.route_id))
        # Resolve the existing binding/context source before selecting a new
        # account. A blank request route must never move a bound session.
        runtime_session = self._session_manager().prepare(request)
        account = self.accounts.resolve(request.provider, runtime_session.backend_route_id, request.runtime_options, bound=bool(runtime_session.backend_session_id))
        if account is None or account.route_id == request.session.backend_route_id:
            return request
        return replace(request, session=replace(request.session, backend_route_id=account.route_id)).validate()


class _ExecutionRequestHandler(socketserver.StreamRequestHandler):
    server: "ExecutionServiceServer"

    def handle(self) -> None:
        raw = self.rfile.readline()
        request_id = ""
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise ValueError("request envelope must be an object")
            request_id = str(request.get("id") or "")
            method = str(request.get("method") or "")
            params = request.get("params")
            if not isinstance(params, dict):
                raise ValueError("request params must be an object")
            actor = self.server.rpc_auth.authenticate(method, params, request.get("auth"))
            if method == "instruction.execute":
                self._serve_instruction(params, request_id, actor)
                return
            if "actor" in params and str(params["actor"] or "").strip() != actor:
                raise PermissionError("RPC actor must match the authenticated assertion")
            from management_common.postgres.commit_observation import observe, observed_failure_state
            with observe() as evidence:
                try:
                    if method == "state.apply_deletion_cleanup":
                        from management_common.state.cleanup_rpc import receive
                        result = receive("ExecutionService", actor, **params)
                    else:
                        result = self.server.dispatch(method, params)
                except Exception as exc:
                    failure = failure_payload(exc)
                    state = observed_failure_state(exc, failure["commit_state"], evidence)
                    if state != failure["commit_state"]:
                        from management_common.operation.errors import remote_failure
                        failure["commit_state"] = state
                        failure["details"].pop("domain_committed", None)
                        raise remote_failure(failure) from exc
                    raise
            response = {"id": request_id, "ok": True, "result": result}
        except Exception as exc:
            response = {
                "id": request_id,
                "ok": False,
                "error": failure_payload(exc),
            }
        try:
            self.wfile.write(
                json.dumps(
                    response,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                + b"\n"
            )
        except (BrokenPipeError, ConnectionResetError):
            return


    def _serve_instruction(self, params: dict[str, Any], request_id: str, verified_caller: str) -> None:
        from management_portal.hatg.socket_server import serve
        from management_portal.hatg.socket_rpc import write_response_line

        try:
            serve(params, request_id, partial(write_response_line, self.wfile),
                  owner="execution", verified_caller=verified_caller)
        except (BrokenPipeError, ConnectionResetError):
            return


from management_common.service.endpoint import LocalServiceSocketMixin


class ExecutionServiceServer(LocalServiceSocketMixin, socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = False
    request_queue_size = socket.SOMAXCONN

    def __init__(
        self,
        socket_path: Path | str,
        scheduler: Scheduler,
        *,
        instance: str = "",
        build_id: str = "",
        preparation: ExecutionPreparation | None = None,
        agent_data: AgentDataStore | None = None,
        maintenance_interval_seconds: float = (
            EXECUTION_MAINTENANCE_INTERVAL_SECONDS
        ),
    ) -> None:
        self.socket_path = Path(socket_path)
        from management_common.service.endpoint import service_endpoint
        self.endpoint = service_endpoint(self.socket_path)
        self.address_family = self.endpoint.family
        from management_common.rpc_auth import RpcAuthenticator
        self.rpc_auth = RpcAuthenticator(self.socket_path)
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.endpoint.is_unix:
            self.socket_path.unlink(missing_ok=True)
        self.scheduler = scheduler
        self.agent_data = agent_data or get_agent_data_store()
        self._referenced_artifacts: set[str] = set()
        self._recheck_artifact_references_at = 0.0
        self.preparation = preparation or ExecutionPreparation(
            session_manager=SessionManager(agent_data=self.agent_data), accounts=scheduler.accounts,
        )
        from .accounts.monitor import AccountMonitor
        self.accounts = self.preparation.accounts
        self.quota_monitor = AccountMonitor(self.accounts, scheduler)
        self.instance = str(instance or "")
        self.build_id = str(build_id or "")
        self.notification_publisher = get_notification_publisher()
        self._maintenance_interval_seconds = max(
            0.1,
            float(maintenance_interval_seconds),
        )
        self._next_maintenance_at = time.monotonic()
        self._next_terminal_cleanup = self._next_artifact_cleanup = self._next_account_history_cleanup = None
        self.started = threading.Event()
        self._closing = threading.Event()
        self._maintenance_thread = None
        super().__init__(self.endpoint.address, _ExecutionRequestHandler)
        if self.endpoint.is_unix:
            os.chmod(self.socket_path, 0o660)
        from management_portal.hatg.kernel import register_kernel
        from . import isa

        isa.attach_server(self)
        from management_portal.hatg.maintenance import InstructionMaintenance

        kernel = isa.build_kernel()
        register_kernel(kernel)
        self.instruction_maintenance = InstructionMaintenance(kernel)

    def serve_forever(self, poll_interval: float = 0.2) -> None:
        from management_common.tasks.runtime import service_lifespan
        self._stop_business_tasks = service_lifespan("ExecutionService")
        self.instruction_maintenance.start()
        self.quota_monitor.start()
        self._next_maintenance_at = time.monotonic()
        threading.Thread(
            target=self._count_self_started_usage, name="execution-self-started-usage", daemon=True,
        ).start()
        if os.name == "nt" and os.environ.get("TFI_SERVICE_DEFINITION"):
            threading.Thread(
                target=self._revive_failed_units, name="execution-revive-failed-units", daemon=True,
            ).start()
        self.started.set()
        super().serve_forever(poll_interval)

    def _revive_failed_units(self) -> None:
        """Windows user units have no service manager restarting a terminated
        supervisor (systemd Restart=, launchd KeepAlive); this pass does."""
        from management_common import tfi_windows_user_services as services

        attempts: dict[str, tuple[int, float]] = {}
        while not self._closing.wait(services.REVIVE_INTERVAL_SECONDS):
            try:
                for result in services.revive_failed(os.environ[services.DEFINITION_ENV], attempts):
                    LOGGER.warning("Failed Windows unit %s: %s", result["service"],
                                   result["result"] if result["result"] == "started"
                                   else "start failed (" + result["error_type"] + ")")
            except Exception:
                LOGGER.exception("Failed Windows units could not be revived")

    def _count_self_started_usage(self) -> None:
        from .providers.catalog import AGENT_PROVIDERS

        while not self._closing.wait(SELF_STARTED_USAGE_INTERVAL_SECONDS):
            for definition in AGENT_PROVIDERS.values():
                try:
                    count = definition.self_started_usage_counter()
                    if count is not None:
                        count(self.agent_data, self.scheduler)
                except Exception:
                    LOGGER.exception("Self-started %s usage could not be counted", definition.label)

    def run_maintenance(self) -> dict[str, int]:
        result = self.scheduler.maintain()
        # Include work just recovered by maintain(). Never prune if projection
        # failed, including the first pass after downtime.
        self._reconcile_terminal_agent_data()
        self._maintain_history(result)
        if time.monotonic() >= getattr(self, '_next_provider_activation_check', 0):
            from .providers.activation import RECONCILE_SECONDS
            self._next_provider_activation_check = time.monotonic() + RECONCILE_SECONDS
            try:
                from .providers.updates import resume_pending_activation
                resume_pending_activation()
            except Exception:
                LOGGER.exception('Could not resume pending provider activation')
        if time.monotonic() >= getattr(self, '_next_backend_reconcile_at', 0):
            # Accounts and model APIs registered before they had a resource identity,
            # or changed while a write to the resource registry failed, get their AI backend here.
            try:
                from .accounts import backends
                backends.reconcile()
                self._next_backend_reconcile_at = time.monotonic() + 3600
            except Exception:
                self._next_backend_reconcile_at = time.monotonic() + 300
                LOGGER.exception('AI backends could not be reconciled with the registered accounts')
        if time.monotonic() >= getattr(self, '_next_permission_cleanup_at', 0):
            try:
                from management_portal import permission_system
                permission_system.maintain()
                self._next_permission_cleanup_at = time.monotonic() + 86400
            except Exception:
                self._next_permission_cleanup_at = time.monotonic() + 300
                LOGGER.exception('Expired temporary credential cleanup failed')
        return result

    def _maintain_history(self, result: dict[str, int]) -> None:
        # Reserve the first successful tick for recovery, even after slow
        # startup. Run only the oldest due scan per tick after a pause.
        now = time.monotonic()
        if self._next_terminal_cleanup is None:
            self._next_terminal_cleanup = self._next_artifact_cleanup = self._next_account_history_cleanup = now
            return
        due = min(self._next_terminal_cleanup, self._next_artifact_cleanup, self._next_account_history_cleanup)
        if now < due:
            return
        if due == self._next_terminal_cleanup:
            delay = TERMINAL_CLEANUP_INTERVAL_SECONDS
            try:
                removed = self.scheduler.prune_terminal(
                    older_than_epoch=time.time() - TERMINAL_EXECUTION_RETENTION_SECONDS,
                    limit=TERMINAL_CLEANUP_BATCH,
                )
                if removed == TERMINAL_CLEANUP_BATCH:
                    delay = self._maintenance_interval_seconds
            except Exception:
                LOGGER.exception("Terminal execution history cleanup failed")
            self._next_terminal_cleanup = time.monotonic() + delay
        elif due == self._next_artifact_cleanup:
            from .harness.retention import maintain
            try:
                if now >= self._recheck_artifact_references_at:
                    self._referenced_artifacts.clear()
                    self._recheck_artifact_references_at = now + 24 * 3600
                cleanup = maintain(self.agent_data, self._referenced_artifacts)
                LOGGER.info("Harness artifact retention %s", cleanup)
                result["harness_artifacts_removed"] = cleanup.removed
                result["harness_artifact_bytes_removed"] = cleanup.removed_bytes
                self._next_artifact_cleanup = time.monotonic() + (3600 if cleanup.stopped == "complete" else 60)
            except Exception:
                self._next_artifact_cleanup = time.monotonic() + 300
                LOGGER.exception("Expired Harness artifact cleanup failed")
        else:
            from .accounts.observation_store import AccountObservationStore
            try:
                backlog = AccountObservationStore().prune_history(now=time.time())
                self._next_account_history_cleanup = time.monotonic() + (60 if backlog else 3600)
            except Exception:
                self._next_account_history_cleanup = time.monotonic() + 300
                LOGGER.exception("Account observation history cleanup failed")

    def service_actions(self) -> None:
        if self._closing.is_set() or (self._maintenance_thread is not None and self._maintenance_thread.is_alive()):
            return
        now = time.monotonic()
        if now < self._next_maintenance_at:
            return
        self._next_maintenance_at = (
            now + self._maintenance_interval_seconds
        )
        def maintain():
            try:
                self.run_maintenance()
            except Exception:
                LOGGER.exception("ExecutionService maintenance failed")
        # Maintenance owns durable transactions, not the RPC accept loop.
        # Do not wait for it on shutdown: unfinished transactions roll back on
        # process exit and canonical execution recovery repeats the next pass.
        self._maintenance_thread = threading.Thread(target=maintain, name="execution-maintenance", daemon=True)
        self._maintenance_thread.start()

    def shutdown(self) -> None:
        self._closing.set()
        self.scheduler.changes.stop_waits()
        super().shutdown()

    def server_close(self) -> None:
        stop_tasks = getattr(self, "_stop_business_tasks", None)
        if stop_tasks:
            stop_tasks()
        self._closing.set()
        self.scheduler.changes.stop_waits()
        from contextlib import nullcontext
        phase = getattr(self, '_shutdown_phase', lambda _name: nullcontext())
        maintenance = getattr(self, 'instruction_maintenance', None)
        if maintenance is not None:
            with phase('instruction_maintenance'):
                maintenance.stop()
        worker = self._maintenance_thread
        if worker is not None and worker is not threading.current_thread():
            with phase('maintenance_worker'):
                worker.join(timeout=1.0)
        with phase('quota_monitor'):
            self.quota_monitor.close()
        with phase('rpc_threads'):
            super().server_close()
        if self.endpoint.is_unix:
            with phase('endpoint_remove'):
                self.socket_path.unlink(missing_ok=True)

    def publish_change(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """Announce a changed Execution to its observers; return the snapshot."""

        execution_id = str(snapshot.get("execution_id") or "")
        if execution_id:
            request = (
                snapshot.get("request")
                if isinstance(snapshot.get("request"), dict)
                else {}
            )
            self.notification_publisher.publish(
                notification_subject("execution", execution_id),
                {
                    "kind": "changed",
                    "status": str(snapshot.get("status") or ""),
                    "actor": str(
                        request.get("actor") or snapshot.get("actor") or ""
                    ),
                },
            )
        return snapshot

    def project_activity(
        self,
        execution_id: str,
        event_type: str,
        activity: dict[str, Any],
    ) -> None:
        """Append a Worker's activity to the shared log and announce it."""

        activity_path = execution_activity_path(execution_id)
        if activity_path is None:
            raise RuntimeError("execution activity binding is invalid")
        append_execution_activity(activity_path, [activity])
        self.notification_publisher.publish(
            notification_subject("execution", execution_id, scope="activity"),
            {
                "kind": "activity",
                "type": event_type,
                "actor": str(activity.get("actor") or ""),
            },
        )

    def _reconcile_terminal_agent_data(self) -> None:
        running = {
            str(row["execution_id"]).strip(): row["actor_ref"]
            for row in self.agent_data.running_executions() if row.get("execution_id")
        }
        if not running:
            return
        # The common case needs no result, request, or event history. A
        # terminal candidate still gets its authoritative snapshot and CAS.
        states = self.scheduler.states(running)
        for clean_execution_id in running:
            state = states.get(clean_execution_id)
            if state is not None and state["status"] not in TERMINAL_STATUSES:
                continue
            try:
                snapshot = self.scheduler.snapshot(clean_execution_id, include_events=False)
            except KeyError:
                continue
            status = str(snapshot.get("status") or "").strip()
            if status not in TERMINAL_STATUSES:
                continue
            result = (
                snapshot.get("result")
                if isinstance(snapshot.get("result"), dict)
                else {}
            )
            scheduler_state = (
                snapshot.get("scheduler")
                if isinstance(snapshot.get("scheduler"), dict)
                else {}
            )
            usage = dict(result.get("usage") or {})
            if result.get("accounted_usage"):
                usage["accounted"] = result["accounted_usage"]
            changed = self.agent_data.finish_execution(
                clean_execution_id,
                status=status,
                only_if_running=True,
                finished_at=str(scheduler_state.get("updated_at") or ""),
                usage=usage,
            )
            if changed:
                self.publish_change(snapshot)

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        handler = RPC_HANDLERS.get(method)
        if handler is None:
            raise ValueError(f"unsupported ExecutionService method: {method}")
        return handler(self, params)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Run the TFI Portal ExecutionService control plane."
    )
    root.add_argument(
        "--socket",
        type=Path,
        default=execution_service_socket(),
    )
    root.add_argument(
        "--max-concurrency",
        type=int,
        default=int(configuration().option('PORTAL_EXECUTION_MAX_CONCURRENCY')),
    )
    root.add_argument(
        "--dispatch-interval-min-seconds",
        type=float,
        default=float(
            configuration().option('PORTAL_EXECUTION_DISPATCH_INTERVAL_MIN_SECONDS')
        ),
    )
    root.add_argument(
        "--dispatch-interval-max-seconds",
        type=float,
        default=float(
            configuration().option('PORTAL_EXECUTION_DISPATCH_INTERVAL_MAX_SECONDS')
        ),
    )
    return root


def main() -> int:
    configure_process(component='execution')
    loaded_modules.track()
    args = parser().parse_args()
    from .service_lifecycle import ServiceLifecycle
    from .schema import install_execution_schema
    install_execution_schema()
    accounts = default_execution_accounts()
    scheduler = Scheduler(
        accounts=accounts,
        quota_reserve_enabled=True,
        max_concurrency=args.max_concurrency,
        dispatch_interval_min_seconds=(
            args.dispatch_interval_min_seconds
        ),
        dispatch_interval_max_seconds=(
            args.dispatch_interval_max_seconds
        ),
    )
    server = ExecutionServiceServer(
        args.socket,
        scheduler,
        instance=load_instance().name,
        build_id=configuration().build_id,
        agent_data=get_agent_data_store(),
    )
    return ServiceLifecycle(server).run()


if __name__ == "__main__":
    raise SystemExit(main())
