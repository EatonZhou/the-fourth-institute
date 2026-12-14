from __future__ import annotations
from management_common.runtime_configuration import configuration, configure_process, bind_configuration

from importlib import import_module

from management_common.clock import utc_now_offset_seconds as _now_iso
from . import local_dispatch
from management_common.service_rpc import json_value

import argparse
import concurrent.futures
import inspect
import json
import logging
import multiprocessing
import os
import socket
import socketserver
from management_common import loaded_modules
from management_common.instance.manifest import load as load_instance
from management_common.service.shutdown import DrainingStreamServer, serve_until_stopped, stop_workers
from management_common.service.endpoint import LocalServiceSocketMixin, service_endpoint
import threading
import time
from collections import deque
from concurrent.futures.process import BrokenProcessPool
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from management_portal.notifications import (
    get_notification_publisher,
)
from management_portal.execution import event_projection
from management_portal.society_service.runtime.backend_adapter import (
    build_backend_runtime_ports,
)
from management_portal.society_service.runtime.contracts import (
    ResidentWakeRequest,
)

from .errors import SocietyServiceUnavailable
from .config import society_service_socket
from .state_store import get_lineage_data_store
from .resident.conversation_stream import get_repository as get_resident_conversation_stream
from .changes import (
    collect_changes,
    publish_collected_changes,
    set_local_change_handler,
)
from .contracts import (
    DOMAIN_METHODS,
    SOCIETY_SERVICE_SCHEMA,
    Operation,
    operation_contract,
)
from .lineage import message_events as lineage_message_events
from .coordinator import LineageCoordinator
from .lifecycle import (
    set_execution_cancellation_handler,
    set_execution_wake_handler,
)
from .active_agent_projection import publish_changed as publish_active_agents_changed
from .application import configure_default_domain_ports
from .resident.conversation_event_relay import ResidentConversationEventRelay
from . import execution_client, principal_hierarchy_domain, resource_client


def _initialize_read_worker(role: str = 'read', runtime_configuration=None, generation_clock=None) -> None:
    """Initialize one read-only Lineage projection process."""

    loaded_modules.track()
    if runtime_configuration is not None:
        bind_configuration(runtime_configuration)
    if generation_clock is not None:
        from management_common.state.notifications import bind_read_worker
        bind_read_worker(generation_clock)
    configure_process(component='society', society_read_worker=True)
    configure_default_domain_ports()
    from . import memory_profile
    memory_profile.install(role=role)
    memory_profile.start()
    # Stores initialize on the first real read. Warming an otherwise idle
    # projection process opens several domain pools in each service generation.


def _read_worker_identity(delay: float = 0.0) -> int:
    if delay > 0:
        time.sleep(delay)
    return os.getpid()


def _execute_read_domain_call(params: dict[str, Any]) -> Any:
    from .read_snapshot import read_snapshot_scope
    from .resident.lineage import access_snapshot_scope

    with read_snapshot_scope(), access_snapshot_scope():
        return _execute_scoped_read_domain_call(params)


def _execute_scoped_read_domain_call(params: dict[str, Any]) -> Any:
    """Execute one canonical read in a process without runtime side effects."""

    domain = str(params.get("domain") or "")
    method = str(params.get("name") or "")
    args = params.get("args")
    kwargs = params.get("kwargs")
    handler, bound = _bind_domain_call(domain, method, args, kwargs)
    operation = operation_contract(domain, method)
    if operation.mode != "read":
        raise ValueError(f"unsupported SocietyService read: {domain}.{method}")

    lineage_id = _operation_lineage_id(operation, bound)
    lineage_module = _domain_module("lineage")
    state_scope = lineage_module.lineage_state_scope(lineage_id, f"{domain}.{method}") if lineage_id else nullcontext()
    with state_scope:
        return _invoke_domain(operation, handler, bound)


# Dev and Release each run a SocietyService on the same cores: twelve read
# processes apiece, three more for Inbox activity.  A busy read process holds
# a PostgreSQL connection only while a domain read is using it; the common
# database boundary releases idle read-worker connections immediately.
DEFAULT_READ_WORKERS = 12
CONVERSATION_INDEX_WORKERS = 3
# A restarted read pool holds its lock while the new workers start.
READ_POOL_START_SECONDS = 60.0
# Absorb short page-load bursts without letting a slow dependency queue
# arbitrary amounts of work in ProcessPoolExecutor.
READ_QUEUE_SECONDS = 0.5


def _read_domain_response(params: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "result": _execute_read_domain_call(params)}
    except Exception as exc:
        return {"ok": False, "error": _error_payload(exc)}


def _is_read_instruction(params: Any) -> bool:
    from management_portal.hatg.catalog import declaration
    from management_portal.hatg.contracts import InstructionCall
    from management_portal.hatg.contracts import InstructionError

    if not isinstance(params, dict) or "recovery_release" in params:
        return False
    try:
        call = InstructionCall.from_payload(params.get("call"))
        target = declaration(call.instruction, scope=params.get("scope", "instruction"))
    except (ValueError, TypeError, KeyError, InstructionError):
        return False
    return target.owner_for(call.arguments) == "lineage" and not target.mutates and not target.streaming


def _read_instruction_response(params: dict[str, Any], request_id: str, verified_caller: str) -> dict[str, Any]:
    from management_portal.hatg.socket_server import serve
    from .read_snapshot import read_snapshot_scope
    from .resident.lineage import access_snapshot_scope

    if not _is_read_instruction(params):
        raise ValueError("Lineage read workers only accept non-streaming read instructions")
    responses: list[dict[str, Any]] = []
    with read_snapshot_scope(), access_snapshot_scope():
        serve(params, request_id, responses.append, owner="lineage", verified_caller=verified_caller)
    if len(responses) != 1:
        raise RuntimeError("A read instruction must return exactly one response")
    return responses[0]


class _ReadAdmission:
    """One bounded FIFO per pool. Wait in the caller, before submission."""

    def __init__(self, workers):
        self.workers = workers
        self.limit = workers * 2
        self.lock = threading.Lock()
        self.waiters = deque()
        self.closed = False
        self.active = self.queued = self.timeouts = self.overflow = 0

    def acquire(self):
        with self.lock:
            if self.closed:
                raise RuntimeError("Lineage read pool is stopping")
            if not self.waiters and self.active < self.workers:
                self.active += 1
                return True
            if len(self.waiters) >= self.limit:
                self.overflow += 1
                return False
            deadline = time.monotonic() + READ_QUEUE_SECONDS
            ticket = threading.Condition(self.lock)
            self.waiters.append(ticket)
            self.queued += 1
            try:
                while not self.closed:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.timeouts += 1
                        return False
                    if self.waiters[0] is ticket and self.active < self.workers:
                        self.active += 1
                        return True
                    ticket.wait(remaining)
                raise RuntimeError("Lineage read pool is stopping")
            finally:
                self.waiters.remove(ticket)
                # Several workers may have finished before this caller woke.
                self._wake_next()

    def _wake_next(self):
        if self.waiters and self.active < self.workers:
            self.waiters[0].notify()

    def release(self, _future=None):
        with self.lock:
            self.active -= 1
            self._wake_next()

    def close(self):
        with self.lock:
            self.closed = True
            for ticket in self.waiters:
                ticket.notify()

    def snapshot(self):
        with self.lock:
            return {"active": self.active, "waiting": len(self.waiters), "max_waiting": self.limit,
                    "queued": self.queued, "timeouts": self.timeouts, "overflow": self.overflow}


class LineageReadProcessPool:
    """Fixed multi-process execution boundary for canonical read projections."""

    def __init__(self, workers: int, *, role: str = 'read') -> None:
        self.workers = max(0, int(workers))
        self._admission = _ReadAdmission(self.workers)
        self._restart = threading.Lock()
        self._role = role
        self._lock = threading.Lock()
        self._executor: concurrent.futures.ProcessPoolExecutor | None = None
        self._closed = False
        # Set before close() takes the lock. A service stop kills the workers,
        # so a read may be restarting the pool while holding the lock; it gives
        # up on seeing this instead of keeping close() waiting.
        self._stopping = threading.Event()
        if self.workers:
            self._start()

    def _new_executor(self) -> concurrent.futures.ProcessPoolExecutor:
        from management_common.state.notifications import generations
        return concurrent.futures.ProcessPoolExecutor(
            max_workers=self.workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_initialize_read_worker,
            initargs=(self._role, configuration(), generations()),
        )

    def _start(self) -> None:
        executor = self._new_executor()
        try:
            futures = [
                executor.submit(_read_worker_identity, 0.05)
                for _ in range(self.workers)
            ]
            deadline = time.monotonic() + READ_POOL_START_SECONDS
            pending = set(futures)
            while pending:
                if self._stopping.is_set():
                    raise RuntimeError("Lineage read pool is stopping")
                if time.monotonic() >= deadline:
                    raise RuntimeError("Lineage read workers did not start")
                _done, pending = concurrent.futures.wait(pending, timeout=0.1)
            for future in futures:
                future.result()
        except BaseException:
            # These workers started after any stop signal, so nothing else ends them.
            _terminate_executor(executor)
            raise
        self._executor = executor

    def _replace(self, failed: concurrent.futures.ProcessPoolExecutor) -> None:
        with self._lock:
            if self._closed or self._stopping.is_set() or self._executor is not failed:
                return
            failed.shutdown(wait=False, cancel_futures=True)
            self._start()

    def _schedule_replacement(self, failed):
        if not self._restart.acquire(blocking=False):
            return

        def replace():
            try:
                self._replace(failed)
            except Exception:
                logging.getLogger(__name__).exception("Could not restart Society read workers")
            finally:
                self._restart.release()

        try:
            threading.Thread(target=replace, name="society-read-restart", daemon=True).start()
        except BaseException:
            self._restart.release()
            raise

    def _submit(self, function, *args) -> Any:
        if self._closed or self._stopping.is_set():
            raise RuntimeError("Lineage read pool is stopping")
        if not self.workers:
            return function(*args)
        if not self._admission.acquire():
            raise SocietyServiceUnavailable("Lineage read workers are busy", retryable=True,
                                           commit_state="not_committed")
        executor = self._executor
        try:
            try:
                if executor is None or self._stopping.is_set():
                    raise RuntimeError("Lineage read pool is stopping")
                future = executor.submit(function, *args)
            except BaseException:
                self._admission.release()
                raise
            # The reader is available when the future completes, even if the
            # request thread hasn't resumed or has already gone away.
            future.add_done_callback(self._admission.release)
            return future.result()
        except BrokenProcessPool as exc:
            self._schedule_replacement(executor)
            raise SocietyServiceUnavailable("Lineage read workers are restarting", retryable=True,
                                           commit_state="not_committed") from exc

    def call_instruction(self, params: dict[str, Any], request_id: str, verified_caller: str) -> dict[str, Any]:
        return self._submit(_read_instruction_response, params, request_id, verified_caller)

    def call(self, params: dict[str, Any]) -> Any:
        response = self._submit(_read_domain_response, params)
        if not response["ok"]:
            from .transport import SocietyServiceClient

            SocietyServiceClient._raise_remote_error(response["error"])
        return response["result"]

    def health(self) -> dict[str, Any]:
        executor = self._executor
        # Warm-up tasks may all run on a subset of ready children. Report the
        # executor's actual generation, including a child with no warm-up task.
        processes = _executor_processes(executor) if executor is not None else []
        return {
            "enabled": bool(self.workers),
            "workers": self.workers,
            "admission": self._admission.snapshot(),
            "worker_pids": sorted({process.pid for process in processes if process.pid is not None}),
        }

    def close(self) -> None:
        self._stopping.set()
        self._admission.close()
        with self._lock:
            self._closed = True
            executor = self._executor
            self._executor = None
        if executor is not None:
            _terminate_executor(executor)


def _executor_processes(executor: concurrent.futures.ProcessPoolExecutor) -> list:
    # Python 3.12 has no public process inventory. Keep its one representation
    # here for health and shutdown rather than maintaining a second PID cache.
    return list((executor._processes or {}).values())


def _terminate_executor(executor: concurrent.futures.ProcessPoolExecutor) -> None:
    # Python 3.12 has no public terminate_workers API. These workers
    # only execute reads, so ending an in-flight read cannot lose a job.
    processes = _executor_processes(executor)
    executor.shutdown(wait=False, cancel_futures=True)
    for process in processes:
        if process.is_alive():
            process.terminate()
    deadline = time.monotonic() + 3.0
    for process in processes:
        process.join(max(0.0, deadline - time.monotonic()))
    for process in processes:
        if process.is_alive():
            process.kill()
    for process in processes:
        process.join(timeout=0.2)


def _domain_module(domain: str) -> Any:
    if domain == "resident":
        from .resident import domain as resident_domain

        return resident_domain
    if domain == "lineage":
        from .lineage import domain as lineage_domain

        return lineage_domain
    raise ValueError(f"unsupported SocietyService domain: {domain}")


def _sync_template_structure() -> dict[str, Any]:
    from .templates import familize

    return familize.sync_all_generated_structure()


def _domain_handler(domain: str, method: str) -> Any:
    return local_dispatch._domain_handler(domain, method, importer=import_module)


def _bind_domain_call(domain: str, method: str, args: object, kwargs: object):
    return local_dispatch._bind_domain_call(domain, method, args, kwargs, handler_lookup=_domain_handler)


def _operation_lineage_id(operation: Operation, bound: inspect.BoundArguments) -> str:
    return local_dispatch._operation_lineage_id(
        operation, bound, membership=lambda target: _domain_module("resident").resident_aggregate_lineage_id(target),
    )


_invoke_domain = local_dispatch._invoke_domain


_error_payload = local_dispatch._error_payload


def _validate_domain_handlers() -> None:
    invalid: list[str] = []
    for domain, methods in DOMAIN_METHODS.items():
        for method in methods:
            try:
                handler = _domain_handler(domain, method)
            except (AttributeError, ImportError):
                invalid.append(f"{domain}.{method} (missing)")
                continue
            if not callable(handler):
                invalid.append(f"{domain}.{method} (not callable)")
                continue
            operation = operation_contract(domain, method)
            if operation.mode not in {"read", "write"} or not operation.authority:
                invalid.append(f"{domain}.{method} (invalid operation semantics)")
            if operation.scope not in {"owner", "resident", "lineage"}:
                invalid.append(f"{domain}.{method} (invalid scope)")
            if operation.target and operation.target.split(".")[0] not in inspect.signature(handler).parameters:
                invalid.append(f"{domain}.{method} (missing scope argument {operation.target})")
            if operation.result:
                from .result_contracts import result_schema
                result_schema(operation.result)
    if invalid:
        raise RuntimeError(
            "invalid SocietyService domain contract: " + ", ".join(sorted(invalid))
        )


class _LocalDomain(local_dispatch.LocalDomain):
    def __init__(self, domain: str) -> None:
        super().__init__(
            domain, bind_call=_bind_domain_call, resolve_scope=_operation_lineage_id,
            diagnostics=lambda *args: _domain_module("lineage").lineage_state_scope(*args),
        )


class LocalSocietyService(local_dispatch.LocalDomainClient):
    """Compose the domain hosts before serving in-process calls."""

    def __init__(self) -> None:
        configure_default_domain_ports()
        super().__init__(_LocalDomain)


def _start_resident_context_worker() -> None:
    """Resident discovery's mechanical work; a failure here never stops the service."""

    import logging

    try:
        from .resident_context.worker import start_worker

        start_worker()
    except Exception:  # noqa: BLE001 - discovery is optional for every other operation
        logging.getLogger(__name__).warning("Resident discovery worker did not start", exc_info=True)


class _LineageRequestHandler(socketserver.StreamRequestHandler):
    server: "SocietyServiceServer"

    def handle(self) -> None:
        request_id = ""
        try:
            request = json.loads(self.rfile.readline())
            if not isinstance(request, dict):
                raise ValueError("request envelope must be an object")
            request_id = str(request.get("id") or "")
            params = request.get("params")
            if not isinstance(params, dict):
                raise ValueError("request params must be an object")
            method = str(request.get("method") or "")
            actor = self.server.rpc_auth.authenticate(method, params, request.get("auth"))
            if method == "instruction.execute":
                self.server.serve_instruction(params, request_id, self._write_line, verified_caller=actor)
                return
            if method == "state.apply_deletion_cleanup":
                from management_common.state.cleanup_rpc import receive
                result = receive("SocietyService", actor, **params)
            else:
                result = self.server.dispatch(method, params)
            response = {"id": request_id, "ok": True, "result": json_value(result)}
        except Exception as exc:
            response = {"id": request_id, "ok": False, "error": _error_payload(exc)}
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


    def _write_line(self, payload: dict[str, Any]) -> None:
        from management_portal.hatg.socket_rpc import write_response_line

        write_response_line(self.wfile, json_value(payload))


class SocietyServiceServer(LocalServiceSocketMixin, DrainingStreamServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = socket.SOMAXCONN

    def __init__(
        self,
        socket_path: Path | str,
        *,
        publisher: object | None = None,
        housekeeping_seconds: float = 300.0,
        enable_projections: bool | None = None,
        read_workers: int = 0,
    ) -> None:
        _validate_domain_handlers()
        configure_default_domain_ports()
        self.socket_path = Path(socket_path)
        self.endpoint = service_endpoint(self.socket_path)
        self.address_family = self.endpoint.family
        from management_common.rpc_auth import RpcAuthenticator
        self.rpc_auth = RpcAuthenticator(self.socket_path)
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.endpoint.is_unix:
            self.socket_path.unlink(missing_ok=True)
        self.publisher = publisher or get_notification_publisher()
        self.projections_enabled = (
            configuration().owns_service('society')
            if enable_projections is None
            else bool(enable_projections)
        )
        self.resident_conversation_event_relay = ResidentConversationEventRelay(
            get_lineage_data_store(),
            self.publisher,
        )
        self.runtime_ports = build_backend_runtime_ports()

        def housekeeping() -> None:
            event_projection.prune_execution_activity(
                older_than_epoch=(
                    time.time()
                    - event_projection.ACTIVITY_TRACE_TTL_SECONDS
                ),
                time_budget_seconds=2.0,
            )
            from management_common.state import changes
            get_lineage_data_store().database.write(changes.prune)
            # Finished Trigger Paths are the durable trace of Lineage runs and are never pruned.
            get_lineage_data_store().family_relays.prune()
            orphaned = principal_hierarchy_domain.delete_orphaned_personal_amas()
            if orphaned["failed"]:
                raise RuntimeError(
                    "Personal AMA cleanup failed: " + json.dumps(orphaned["failed"], ensure_ascii=False, sort_keys=True)
                )


        from .resident_quota_intake import QuotaIntakeObserver

        from management_common.tasks.runtime import holds_scanner_lease
        self.coordinator = LineageCoordinator(
            observe_quota_intake=QuotaIntakeObserver().watch,
            resume_residents=lambda: _domain_module(
                "resident"
            ).resume_pending_resident_executions(),
            resume_resident=lambda resident_id: _domain_module(
                "resident"
            ).resume_resident_execution(resident_id),
            reconcile_all=self.runtime_ports.system_events.poll_all,
            recover_program=lambda: _domain_module(
                "lineage"
            ).recover_pending_program_work_as_service(),
            reconcile_lineage=lambda lineage_id: _domain_module(
                "lineage"
            ).reconcile_lineage_system_events_as_service(lineage_id),
            housekeeping=housekeeping,
            housekeeping_seconds=housekeeping_seconds,
            cancel_execution=lambda execution_id, actor: execution_client.service().cancel(
                execution_id, actor=actor, reason="execution cancelled by caller",
            ),
            dispatch_arrival=lambda lineage_id, resident_id, message_id: _domain_module(
                "lineage"
            ).dispatch_message_arrival(lineage_id, resident_id, message_id),
            wake_for_due_sources=True,
            timer_lease=lambda: holds_scanner_lease("SocietyService"),
            sync_templates=_sync_template_structure,
        )
        set_execution_cancellation_handler(self.coordinator.notify_execution_cancellation)
        set_execution_wake_handler(self.coordinator.notify_resident)
        lineage_message_events.set_arrival_handler(self.coordinator.notify_message_arrival)
        if self.projections_enabled:
            set_local_change_handler(self._handle_background_change)
        self.started_at = _now_iso()
        from management_portal.hatg.kernel import register_kernel
        from .isa import build_kernel

        from management_portal.hatg.maintenance import InstructionMaintenance

        kernel = build_kernel()
        register_kernel(kernel)
        self.instruction_maintenance = InstructionMaintenance(kernel)
        super().__init__(self.endpoint.address, _LineageRequestHandler)
        if self.endpoint.is_unix:
            os.chmod(self.socket_path, 0o660)
        self.read_pool = LineageReadProcessPool(read_workers)
        # Full Inbox activity pages cannot occupy the workers that serve Chat;
        # several pages are read at once (one process queued them behind
        # each other into 504s).
        self.conversation_index_pool = LineageReadProcessPool(min(CONVERSATION_INDEX_WORKERS, read_workers), role='index')
        from .memory_profile import configure_runtime
        configure_runtime(self.memory_diagnostics)

    def memory_diagnostics(self) -> dict:
        with self._requests_lock:
            connections = len(self._requests)
        return {'rpc_connections': connections, 'coordinator': self.coordinator.diagnostics(),
                'read_pool': self.read_pool.health(), 'index_pool': self.conversation_index_pool.health()}

    def serve_forever(self, poll_interval: float = 0.2) -> None:
        from .system_workflow_switches import restore

        restore()
        from management_common.tasks.runtime import service_lifespan
        self._stop_business_tasks = service_lifespan("SocietyService", leadership_changed=self.coordinator.notify_scanner_election)
        self.instruction_maintenance.start()
        if self.projections_enabled:
            # Establish the durable event-log tail before any coordinator work
            # can commit new Conversation events.
            self.resident_conversation_event_relay.start()
            from .lineage.effect_script_journal import recover_orphaned_activations
            recover_orphaned_activations()
        self.coordinator.start()
        if self.projections_enabled:
            _start_resident_context_worker()
        super().serve_forever(poll_interval)

    def server_close(self) -> None:
        stop_tasks = getattr(self, "_stop_business_tasks", None)
        if stop_tasks:
            stop_tasks()
        self.begin_shutdown()
        set_execution_cancellation_handler(None)
        set_execution_wake_handler(None)
        lineage_message_events.set_arrival_handler(None)
        if self.projections_enabled:
            set_local_change_handler(None)
        callbacks = {
            "instruction-maintenance": self.instruction_maintenance.stop,
            "coordinator": self.coordinator.stop,
            "read-pool": self.read_pool.close,
            "conversation-index-pool": self.conversation_index_pool.close,
        }
        if self.projections_enabled:
            from .resident_context.worker import stop_worker
            callbacks.update({
                "conversation-relay": self.resident_conversation_event_relay.stop,
                "resident-context": stop_worker,
            })
        stop_workers(callbacks)
        super().server_close()
        if self.endpoint.is_unix:
            self.socket_path.unlink(missing_ok=True)

    def _apply_change(
        self,
        changed_domain: str,
        resource_id: str,
        scope: str,
    ) -> None:
        from .resident import conversation_tail
        if changed_domain == "resident" and scope in {"identity", "projection"}:
            conversation_tail.invalidate(resource_id)
        elif changed_domain == "lineage" and scope != "runtime":
            conversation_tail.invalidate()
        if changed_domain == "resident" and self.projections_enabled:
            publish_active_agents_changed(self.publisher, resource_id, scope=scope)
        if changed_domain == "lineage":
            self.coordinator.notify_lineage(resource_id)

    def _handle_background_change(
        self,
        changed_domain: str,
        resource_id: str,
        scope: str,
    ) -> None:
        self._apply_change(changed_domain, resource_id, scope)

    def _finish_changes(
        self,
        changes: list[tuple[str, str, str, dict[str, Any]]],
    ) -> None:
        for changed_domain, resource_id, scope, _payload in changes:
            self._apply_change(changed_domain, resource_id, scope)
        publish_collected_changes(self.publisher, changes)

    def serve_instruction(self, params: dict[str, Any], request_id: str, write_line: Any, *, verified_caller: str) -> None:
        """``instruction.execute`` (decision_96a887d83e8a); notifications follow the commit."""

        from management_portal.hatg.socket_server import serve

        if self.read_pool.workers and _is_read_instruction(params):
            try:
                try:
                    result = self.read_pool.call_instruction(params, request_id, verified_caller)
                except SocietyServiceUnavailable as exc:
                    from management_portal.hatg.contracts import normalize_error
                    result = {"id": request_id, "ok": False, "error": normalize_error(exc).to_dict()}
                write_line(result)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        with collect_changes() as changes:
            try:
                serve(params, request_id, write_line, owner="lineage", verified_caller=verified_caller)
            except (BrokenPipeError, ConnectionResetError):
                return
            finally:
                self._finish_changes(changes)

    def _domain_call(self, params: dict[str, Any]) -> Any:
        from management_common.operation.identity import operation_identity_scope
        from management_common.principal.principal_core import OperationIdentity
        from management_common.resource.lifecycle import lifecycle_scope
        from management_portal.resources.creation import creation_operation
        domain = str(params.get("domain") or "")
        method = str(params.get("name") or "")
        args = params.get("args")
        kwargs = params.get("kwargs")
        handler, bound = _bind_domain_call(domain, method, args, kwargs)
        operation = operation_contract(domain, method)
        if operation.mode == "read" and self.read_pool.workers and not operation.in_process:
            if (domain == "resident" and method == "list_resident_conversation_activity"
                    and bound.arguments["page_size"] is not None):
                return self.conversation_index_pool.call(params)
            return self.read_pool.call(params)
        lineage_id = _operation_lineage_id(operation, bound)
        lineage_module = _domain_module("lineage")
        state_scope = lineage_module.lineage_state_scope(lineage_id, f"{domain}.{method}") if lineage_id else nullcontext()
        actor = str(bound.arguments.get('actor') or '')
        # The authenticated internal request already binds this domain actor.
        # Nested Resource RPCs need the same operation identity, as ISA calls do.
        identity_scope = operation_identity_scope(OperationIdentity.for_actor(actor)) if actor else nullcontext()
        with collect_changes() as changes:
            try:
                with identity_scope, state_scope, creation_operation(str(params.get('creation_operation_id') or '')), lifecycle_scope(
                    str(params.get('resource_lifecycle_id') or '')
                    if operation.mode == 'write' and 'actor' in bound.arguments else '',
                    actor=actor,
                ):
                    return _invoke_domain(operation, handler, bound)
            finally:
                self._finish_changes(changes)

    def dispatch(self, method: str, params: dict[str, Any]) -> Any:
        if method == "health":
            coordinator = self.coordinator.snapshot()
            conversation_relay = self.resident_conversation_event_relay.health()
            resource_projection = get_lineage_data_store().resident_resource_projection_health()
            lifecycle = _domain_module("resident").resident_lifecycle_health()
            lineage_module = _domain_module("lineage")
            return {
                "ok": not bool(
                    coordinator.get("last_error")
                    or coordinator.get("last_housekeeping_error")
                    or conversation_relay.get("last_error")
                    or resource_projection.get("last_error")
                    or lifecycle.get("last_error")
                )
                and bool(coordinator.get("thread_alive"))
                and (
                    not self.projections_enabled
                    or (
                        bool(conversation_relay.get("running"))
                        and bool(resource_projection.get("running"))
                    )
                ),
                "schema": SOCIETY_SERVICE_SCHEMA,

                "instance": load_instance().name,
                "build_id": str(configuration().build_id or ""),
                "pid": os.getpid(),
                "started_at": self.started_at,
                "read_pool": self.read_pool.health(),
                "conversation_index_pool": self.conversation_index_pool.health(),
                "coordinator": coordinator,
                "state_locks": lineage_module.state_lock_health(),
                "notifications": self.publisher.health(),
                "resident_conversation_event_relay": conversation_relay,
                "resident_resource_projection": resource_projection,
                "resident_lifecycle": lifecycle,
                "lineage_data": get_lineage_data_store().health(),
            }
        if method == "domain.call":
            return self._domain_call(params)
        if method == "runtime.resident.wake":
            request = ResidentWakeRequest.from_payload(params)
            self.coordinator.notify_resident(request.resident_id)
            return {"accepted": True}
        raise ValueError(f"unsupported SocietyService method: {method}")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Run TFI Portal SocietyService")
    root.add_argument("--socket", type=Path, default=society_service_socket())
    root.add_argument(
        "--housekeeping-seconds",
        type=float,
        default=float(
            configuration().society_housekeeping_seconds
        ),
    )
    root.add_argument(
        "--read-workers",
        type=int,
        default=max(
            1,
            int(
                configuration().society_read_workers
            ),
        ),
    )
    return root


def main() -> int:
    args = parser().parse_args()
    from .startup import install
    configure_process(component='society')
    configure_default_domain_ports()
    install()
    loaded_modules.track()
    from .memory_profile import install as install_memory_profile, start as start_memory_profile
    install_memory_profile()
    start_memory_profile()
    get_lineage_data_store()
    get_resident_conversation_stream()
    server = SocietyServiceServer(
        args.socket,
        housekeeping_seconds=args.housekeeping_seconds,
        enable_projections=True,
        read_workers=args.read_workers,
    )
    serve_until_stopped(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
