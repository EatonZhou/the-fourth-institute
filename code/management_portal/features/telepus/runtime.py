"""Telepus settings and instance-owned bridge lifecycle."""
from __future__ import annotations

import subprocess
import time
from typing import Any

from management_common.operation.errors import OperationError
from management_common.instance.manifest import current_instance, load
from management_common import instance_services
from . import configuration as config


def setting(name: str, default: Any = None) -> Any:
    if name == 'telegram_group_support':
        instance = current_instance()
        state = config.snapshot(instance)
        if state.get("telegram") is False:
            return {}
        return config.groups(instance, state)
    return current_instance().site_settings().get('deployment', {}).get('telepus', {}).get(name, default)


COMPONENTS = ('telepus-portal-refresh', 'telepus-telegram-router', 'telepus-weixin-router')
WEIXIN_COMPONENTS = ('telepus-portal-refresh', 'telepus-weixin-router')
UNITS = tuple(component + '.service' for component in COMPONENTS)
CONTROL_ERRORS = (OSError, RuntimeError, ValueError, subprocess.SubprocessError)


def _controller(instance):
    platform = instance_services.platform_name()
    control = instance_services.controller(instance)
    if platform == 'windows':
        # Windows supervises instance components under the signed-in user.
        # Never replace an SCM unit, or promise system-wide automatic startup.
        if not hasattr(control, 'definition'):
            raise RuntimeError('Windows 需要当前用户服务管理器')
        for component in COMPONENTS:
            if component in instance_services.components(instance):
                name = instance_services.unit_name(instance, component)
                path = instance_services.definition_directory(instance) / (name + '.json')
                if path.exists() and control.definition(name) is None:
                    raise RuntimeError('暂不支持 Windows SCM，请使用当前用户模式')
    elif platform not in {'linux', 'macos'}:
        raise RuntimeError('此平台不支持 Telepus 服务控制')
    return control


class TelepusRuntime:
    def __init__(self, *, root=None):
        self.root = load(root).root

    def status(self, components=COMPONENTS) -> dict[str, Any]:
        rows = []
        try:
            instance = load(self.root)
            control = _controller(instance)
            windows = instance_services.platform_name() == 'windows'
            for component in components:
                registered = component in instance_services.components(instance)
                name = instance_services.unit_name(instance, component) if registered else component
                state = control.status(name) if registered else {}
                loaded = state.get('load') == 'loaded'
                rows.append({'name': name, 'loaded': loaded,
                             'active': state.get('active') == 'active',
                             'enabled': bool(loaded and (state.get('active') in ('active', 'activating')
                                                       if windows else control.is_enabled(name)))})
            missing = [row['name'] for row in rows if not row['loaded']]
            running = all(row['active'] for row in rows)
            return {'available': True, 'enabled': any(r['enabled'] or r['active'] for r in rows),
                    'running': running, 'complete': not missing and running and all(r['enabled'] for r in rows),
                    'missing': missing, 'units': rows, 'error': ''}
        except CONTROL_ERRORS as exc:
            return {'available': False, 'enabled': False, 'running': False, 'complete': False,
                    'missing': [], 'units': rows, 'error': str(exc)}

    def ensure_weixin(self):
        instance = load(self.root)
        with config.edit(instance) as state:
            if state.get('weixin') is False:
                raise OperationError('微信已停用，请联系管理员启用', code='telepus.disabled', http_status=409)
            return self._set_enabled(True, WEIXIN_COMPONENTS)

    def set_enabled(self, enabled: bool):
        instance = load(self.root)
        with config.edit(instance) as state:
            if enabled and state.get('identity'):
                from .setup import verify
                verify(config.token(instance, state))
            return self._change(state, enabled, COMPONENTS, ('telegram', 'weixin'))

    def channel(self, channel, enabled, state):
        index = {'telegram': 1, 'weixin': 2}[channel]
        router = COMPONENTS[index]
        other = COMPONENTS[3 - index]
        if enabled:
            selected = (COMPONENTS[0], router)
        else:
            peer = self.status((other,))
            if not peer['available']:
                raise config.SetupError('请先恢复实例服务管理')
            selected = (router,) if peer['enabled'] else (COMPONENTS[0], router)
        return self._change(state, enabled, selected, (channel,))

    def _change(self, state, enabled, selected, channels):
        # A newly spawned router must see its new intent on the first read.
        instance = load(self.root)
        before = dict(state)
        state.update(dict.fromkeys(channels, enabled))
        config.save(instance, state)
        try:
            return self._set_enabled(enabled, selected)
        except Exception:
            if enabled:
                config.save(instance, before)
            raise

    def _set_enabled(self, enabled, components):
        try:
            instance = load(self.root)
            _controller(instance)
            if enabled:
                blocker = instance_services.start_blocker(instance)
                if blocker:
                    raise RuntimeError(blocker)
                for component in components:
                    # Registration locks configuration and verifies definition ownership.
                    # Retry repairs a failed definition write without duplicate processes.
                    instance_services.register_component(self.root, component)
            instance = load(self.root)
            selected = tuple(c for c in components if c in instance_services.components(instance))
            with instance_services.configuration_lock(self.root):
                instance_services.verify_definitions(instance, exact=enabled, selected_components=selected)
                control = _controller(instance)
                for component in selected if enabled else reversed(selected):
                    name = instance_services.unit_name(instance, component)
                    if control.status(name)['load'] == 'loaded':
                        if instance_services.platform_name() == 'windows':
                            (control.start if enabled else control.stop)(name)
                        else:
                            control.set_enabled(name, enabled)
                # launchd bootstrap returns before the child reaches running.
                deadline = time.monotonic() + (30 if instance_services.platform_name() == "windows" else 5)
                while True:
                    after = self.status(components)
                    if after['available'] and (after['complete'] if enabled else not after['enabled']):
                        return after
                    if time.monotonic() >= deadline:
                        raise RuntimeError('Telepus 服务未就绪，请在服务管理中重试启用')
                    time.sleep(0.1)
        except CONTROL_ERRORS as exc:
            raise OperationError('Telepus 消息服务启动或停止失败：' + str(exc),
                                 code='telepus.service_control_failed', http_status=503) from exc
