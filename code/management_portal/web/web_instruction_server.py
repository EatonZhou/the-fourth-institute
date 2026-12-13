"""Portal Web's ``instruction.execute`` socket (decision_96a887d83e8a).

Other services send the instructions Portal Web owns (users, discussion,
inbox, Portal services) to this socket.  The Web process also runs its own
kernel in process for calls arriving at ``/api/instructions/execute``.
"""
from __future__ import annotations
from management_common.runtime_configuration import configuration

import json
from functools import partial
import os
import socket
import socketserver
import threading
from pathlib import Path


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        from management_portal.hatg.socket_server import serve
        from management_portal.hatg.socket_rpc import METHOD, write_response_line

        write_line = partial(write_response_line, self.wfile)
        request_id = ""
        method = None
        try:
            request = json.loads(self.rfile.readline() or b"{}")
            request_id = str(request.get("id") or "")
            method = request.get("method")
            if method not in {METHOD, "tools.list", "tools.execute", "state.apply_deletion_cleanup"}:
                raise ValueError(f"unsupported Portal Web socket method: {request.get('method')}")
            params = request.get("params")
            if not isinstance(params, dict):
                raise ValueError("request params must be an object")
            actor = self.server.rpc_auth.authenticate(method, params, request.get("auth"))
        except Exception as exc:  # noqa: BLE001
            if method == "state.apply_deletion_cleanup":
                from management_common.operation.errors import failure_payload
                write_line({"id": request_id, "ok": False, "error": failure_payload(exc)})
                return
            code = "instruction.forbidden" if isinstance(exc, PermissionError) else "instruction.invalid_arguments"
            write_line({"id": request_id, "ok": False, "error": {"code": code, "message": str(exc)}})
            return
        try:
            if method == "state.apply_deletion_cleanup":
                from management_common.state.cleanup_rpc import receive
                try:
                    result = receive("Web", actor, **params)
                except Exception as exc:
                    from management_common.operation.errors import failure_payload
                    write_line({"id": request_id, "ok": False, "error": failure_payload(exc)})
                else:
                    write_line({"id": request_id, "ok": True, "result": result})
                return
            if method != METHOD:
                from ..resources.tool_gateway import execute, list_tools
                from ..hatg.contracts import InstructionContext
                try:
                    result = (list_tools(actor) if method == "tools.list" else
                              execute(params.get("call"), InstructionContext(actor, "harness",
                                      execution_id=str(params.get("execution_id") or ""),
                                      resource_lifecycle_id=str(params.get("resource_lifecycle_id") or ""))))
                except Exception as exc:
                    from ..hatg.contracts import normalize_error
                    write_line({"id": request_id, "ok": False, "error": normalize_error(exc).to_dict()})
                    return
                write_line({"id": request_id, "ok": True, "result": result})
                return
            serve(params, request_id, write_line, owner="web", verified_caller=actor)
        except (BrokenPipeError, ConnectionResetError):
            return

from management_common.service.endpoint import LocalServiceSocketMixin


class WebInstructionServer(LocalServiceSocketMixin, socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = socket.SOMAXCONN

    def __init__(self, path: Path) -> None:
        from management_portal.hatg.kernel import local_kernel
        from management_portal.hatg.maintenance import InstructionMaintenance

        self.instruction_maintenance = InstructionMaintenance(local_kernel("web"))
        self.path = path
        from management_common.service.endpoint import service_endpoint
        self.endpoint = service_endpoint(path)
        self.address_family = self.endpoint.family
        from management_common.rpc_auth import RpcAuthenticator
        self.rpc_auth = RpcAuthenticator(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.endpoint.is_unix:
            path.unlink(missing_ok=True)
        super().__init__(self.endpoint.address, _Handler)
        if self.endpoint.is_unix:
            os.chmod(path, 0o660)
        self._thread = threading.Thread(target=self.serve_forever, name="portal-web-instructions", daemon=True)

    def start(self) -> "WebInstructionServer":
        self.instruction_maintenance.start()
        self._thread.start()
        return self

    def stop(self) -> None:
        self.instruction_maintenance.stop()
        self.shutdown()
        self.server_close()
        if self.endpoint.is_unix:
            self.path.unlink(missing_ok=True)


def start_web_instruction_server() -> WebInstructionServer | None:
    """Register the Web kernel and open its socket; tests without an instance skip the socket."""

    from management_portal.hatg.kernel import register_kernel
    from management_portal.hatg.socket_rpc import web_service_socket
    from management_portal.web.web_isa import build_kernel

    register_kernel(build_kernel())
    if configuration().isa_routing != "socket":
        return None
    return WebInstructionServer(web_service_socket()).start()
