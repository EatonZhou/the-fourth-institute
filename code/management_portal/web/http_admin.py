"""Administrative HTTP actions for Portal access."""
from __future__ import annotations

import logging
import sys
from urllib.parse import parse_qs

from management_common.feature_contributions import contribution
from management_common.portal import network as portal_network
from management_portal.web import (
    http_auth,
    http_request_body,
    http_responses,
    web_accounts,
)
from management_portal.web.http_routes import RouteDefinition


class AdminHttp:
    def _require_admin(self, request):
        actor = http_auth._get_session_username(request)
        if not actor or web_accounts._PORTAL_ACCESS.user(actor).get("category") != "portal_admin":
            raise PermissionError('Portal administrator account required')

    def instances_get(self, request, _parsed, _actor):
        try:
            self._require_admin(request)
            from management_common.instance_control_jobs import command
            from management_common.instance.manifest import load
            current = str(load().root)
            return http_responses._serve_json(request, 200, command("list", current=current))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_json(request, 503, {"error": str(exc)})

    def instances_post(self, request, _parsed, _actor):
        try:
            self._require_admin(request)
            payload = http_request_body._read_request_json(request)
            if (not isinstance(payload, dict) or set(payload) != {"name", "action"}
                    or payload["action"] not in ("start", "stop")
                    or not isinstance(payload["name"], str)):
                raise ValueError("Only an instance name and start/stop action are accepted")
            from management_common.instance_control_jobs import command
            return http_responses._serve_json(request, 202, command(payload["action"], name=payload["name"]))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {"error": str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {"error": str(exc)})
        except Exception as exc:
            return http_responses._serve_json(request, 503, {"error": str(exc)})

    def network_get(self, request, _parsed, _actor):
        """Read listener information and the current outbound proxy."""
        try:
            self._require_admin(request)
            return http_responses._serve_json(request, 200, portal_network.read_settings())
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except Exception:
            return http_responses._serve_json(request, 500, {'error': '无法读取网络设置'})

    def network_post(self, request, _parsed, _actor):
        try:
            self._require_admin(request)
            payload = http_request_body._read_request_json(request)
            if not isinstance(payload, dict) or set(payload) != {'proxy', 'expected_revision'}:
                raise ValueError('只接受代理设置与读取版本')
            result = portal_network.update_proxy(payload['proxy'], expected_revision=payload['expected_revision'])
            return http_responses._serve_json(request, 200, result)
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except portal_network.ProxyConflict as exc:
            return http_responses._serve_json(request, 409, {'error': str(exc)})
        except ValueError:
            # Never echo credentials from malformed input or existing files.
            return http_responses._serve_json(request, 400, {'error': '代理设置无效，请检查代理地址和字段后重试'})
        except Exception:
            return http_responses._serve_json(request, 500, {'error': '无法保存代理设置，请重试'})

    def wall_scheduling_get(self, request, _parsed, _actor):
        try:
            self._require_admin(request)
            scheduling = contribution("web.wall_scheduling_status")
            if scheduling is None:
                return http_responses._serve_json(request, 404, {"error": "WALL scheduling is unavailable"})
            return http_responses._serve_json(request, 200, scheduling())
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except Exception:
            return http_responses._serve_json(request, 503, {'error': '无法读取 WALL 定时任务状态'})

    def wall_scheduling_post(self, request, _parsed, _actor):
        try:
            self._require_admin(request)
            payload = http_request_body._read_request_json(request)
            if set(payload) != {'enabled'}:
                raise ValueError('只接受 enabled 开关')
            scheduling = contribution("web.wall_set_scheduling_enabled")
            if scheduling is None:
                return http_responses._serve_json(request, 404, {"error": "WALL scheduling is unavailable"})
            return http_responses._serve_json(request, 200, scheduling(payload['enabled']))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception:
            return http_responses._serve_json(request, 503, {'error': '无法保存 WALL 定时任务状态'})

    def feature_switch_get(self, request, parsed, _actor):
        try:
            self._require_admin(request)
            from management_portal.society_service.shared import portal_feature_switches
            name = parse_qs(parsed.query).get('name', [''])[0]
            return http_responses._serve_json(request, 200, portal_feature_switches.status(name, http_auth._get_session_username(request)))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            logging.exception('Failed to read Portal feature switch')
            return http_responses._serve_json(request, 503, {'error': str(exc)})

    def feature_switch_post(self, request, _parsed, _actor):
        try:
            self._require_admin(request)
            payload = http_request_body._read_request_json(request)
            if not isinstance(payload, dict) or set(payload) != {'name', 'enabled'}:
                raise ValueError('只接受 name 和 enabled')
            from management_portal.society_service.shared import portal_feature_switches
            return http_responses._serve_json(request, 200, portal_feature_switches.set_enabled(payload['name'], payload['enabled'], http_auth._get_session_username(request)))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            logging.exception('Failed to update Portal feature switch')
            return http_responses._serve_json(request, 503, {'error': str(exc)})

    def paths_get(self, request, _parsed, _actor):
        """The data directory page: instance root, area and fixed locations with free space."""
        try:
            self._require_admin(request)
            from management_common.instance.areas import area_report
            from management_common.instance.manifest import load
            return http_responses._serve_json(request, 200, area_report(load(), measure=False))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_json(request, 500, {'error': str(exc)})

    def paths_usage_get(self, request, parsed, _actor):
        """One directory's size; measuring a large area takes a while."""
        try:
            self._require_admin(request)
            from management_common.instance import areas as instance_areas
            from management_common.instance.manifest import AREAS, FIXED_DIRECTORIES, load
            name = parse_qs(parsed.query).get('name', [''])[0]
            instance = load()
            if name in AREAS:
                path = instance.area(name)
            elif name in FIXED_DIRECTORIES:
                path = instance.directory(name)
            else:
                raise ValueError('Unknown data directory')
            return http_responses._serve_json(request, 200, {'name': name, 'size': instance_areas.directory_size(path)})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_json(request, 500, {'error': str(exc)})

    def paths_post(self, request, _parsed, _actor):
        """Submit「移动区域」: only an area name and its new absolute location are accepted."""
        try:
            self._require_admin(request)
            payload = http_request_body._read_request_json(request)
            if (not isinstance(payload, dict) or set(payload) != {'area', 'target'}
                    or not all(isinstance(payload[key], str) for key in payload)):
                raise ValueError('Only an area and its new absolute location are accepted')
            from management_common.instance.manifest import load
            from management_common.instance_control_jobs import submit_area_move
            return http_responses._serve_json(request, 202, submit_area_move(load().name, payload['area'], payload['target']))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except ValueError as exc:
            return http_responses._serve_json(request, 400, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_json(request, 503, {'error': str(exc)})

    def paths_operation_get(self, request, _parsed, _actor):
        """The instance's current or last control operation, an area move included."""
        try:
            self._require_admin(request)
            from management_common.instance.manifest import load
            from management_common.instance_control_jobs import operation
            return http_responses._serve_json(request, 200, {'operation': operation(load().root)})
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except Exception as exc:
            return http_responses._serve_json(request, 503, {'error': str(exc)})

    def access_control_get(self, request, _parsed, _actor):
        actor = http_auth._get_session_username(request) or ''
        try:
            return http_responses._serve_json(request, 200, web_accounts._admin_access_payload(actor))
        except PermissionError as exc:
            return http_responses._serve_json(request, 403, {'error': str(exc)})
        except Exception as exc:
            print(f'Portal access-control read failed: {type(exc).__name__}', file=sys.stderr)
            return http_responses._serve_json(request, 500, {'error': 'Unable to load access control.'})

    def routes(self):
        """The administration API."""
        return (
            RouteDefinition("GET", "/api/admin/access-control", self.access_control_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/admin/network", self.network_get, "portal-portal-get"),
            RouteDefinition("POST", "/api/admin/network", self.network_post, "portal-portal-post"),
            RouteDefinition("GET", "/api/admin/instances", self.instances_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/admin/paths", self.paths_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/admin/paths/usage", self.paths_usage_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/admin/paths/operation", self.paths_operation_get, "portal-portal-get"),
            RouteDefinition("POST", "/api/admin/paths", self.paths_post, "portal-portal-post"),
            RouteDefinition("GET", "/api/admin/wall-scheduling", self.wall_scheduling_get, "portal-portal-get"),
            RouteDefinition("GET", "/api/admin/feature-switch", self.feature_switch_get, "portal-portal-get"),
            RouteDefinition("POST", "/api/admin/instances", self.instances_post, "portal-portal-post"),
            RouteDefinition("POST", "/api/admin/wall-scheduling", self.wall_scheduling_post, "portal-portal-post"),
            RouteDefinition("POST", "/api/admin/feature-switch", self.feature_switch_post, "portal-portal-post"),
        )
