"""Device terminal HTTP routes."""

from urllib.parse import parse_qs

from management_portal.web import (
    http_auth,
    http_request_body,
    http_responses,
    local_terminal_backend,
)
from management_portal.web.http_routes import RouteDefinition


class TerminalHttp:
    def read(self, request, parsed, _actor):
        qs = parse_qs(parsed.query)
        session_id = str((qs.get("session_id") or [""])[0]).strip()
        cursor = str((qs.get("cursor") or ["0"])[0]).strip()
        actor = http_auth._get_session_username(request) or ""
        try:
            return http_responses._serve_json(request, 200, local_terminal_backend.read_terminal(actor, session_id, cursor))
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def start(self, request, _parsed, _actor):
        payload = http_request_body._read_request_json(request)
        actor = http_auth._get_session_username(request) or ""
        try:
            device_id = str(payload.get("device_id") or "")
            if not device_id:
                # This route only reaches Devices; the host shell has its own route.
                raise KeyError("device_id is required")
            result = local_terminal_backend.open_terminal(
                actor,
                device_id=device_id,
                session_id=str(payload.get("session_id") or ""),
                cols=payload.get("cols"),
                rows=payload.get("rows"),
            )
            return http_responses._serve_json(request, 200, result)
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {"error": str(exc)})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def input(self, request, _parsed, _actor):
        return self._io(request, "input")

    def control(self, request, _parsed, _actor):
        return self._io(request, "control")

    def _io(self, request, operation):
        payload = http_request_body._read_request_json(request)
        actor = http_auth._get_session_username(request) or ""
        try:
            if operation == "input":
                result = local_terminal_backend.write_terminal(
                    actor,
                    str(payload.get("session_id") or ""),
                    str(payload.get("input") or ""),
                )
            else:
                result = local_terminal_backend.control_terminal(
                    actor,
                    str(payload.get("session_id") or ""),
                    str(payload.get("action") or ""),
                    payload.get("cols"),
                    payload.get("rows"),
                    payload.get("cursor"),
                    payload.get("cwd"),
                )
            return http_responses._serve_json(request, 200, result)
        except KeyError as exc:
            return http_responses._serve_json(request, 404, {"error": str(exc)})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_exception_json(request, exc)

    def routes(self):
        """The terminal API."""
        return (
            RouteDefinition("GET", "/api/terminal/read", self.read, "portal-terminal"),
            RouteDefinition("POST", "/api/terminal/start", self.start, "portal-terminal"),
            RouteDefinition("POST", "/api/terminal/input", self.input, "portal-terminal"),
            RouteDefinition("POST", "/api/terminal/control", self.control, "portal-terminal"),
        )
