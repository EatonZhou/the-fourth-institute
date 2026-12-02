#!/usr/bin/env python3
"""Provider service units: Codex app-server instances and the Claude backend.

Provider daemons and account hosts are components registered in the selected
instance's manifest. Their definitions are created, verified and removed only
through management_common.instance_services, which checks that a definition selects this
same instance; nothing here operates a service outside that inventory.
"""
from __future__ import annotations

import subprocess
import sys
import os
from pathlib import Path
from typing import Any

SOURCE_ROOT = Path(__file__).resolve().parents[3]
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))
sys.dont_write_bytecode = True
from management_common.file.lock import lock_stream
from management_common import code_environment
from management_common.code_environment import provider_entry

from management_portal.execution.providers.unit_control import (
    _instance as _instance,
    _daemon_component as _daemon_component,
    _definition_path as _definition_path,
    installation_service_name as installation_service_name,
    provider_runtime_services as provider_runtime_services,
    provider_account_services as provider_account_services,
    _run as _run,
    _define as _define,
    _undefine as _undefine,
    claude_account_service as claude_account_service,
    kimi_account_service as kimi_account_service,
    antigravity_account_service as antigravity_account_service,
    _account_service as _account_service,
    _codex_component as _codex_component,
    _codex_unit as _codex_unit,
    _native_codex_controller as _native_codex_controller,
    _native_codex_state as _native_codex_state,
    verify_native_codex_services as verify_native_codex_services,
    start_codex_instance as start_codex_instance,
    stop_codex_instance as stop_codex_instance,
    remove_codex_instance as remove_codex_instance,
    codex_instance_state as codex_instance_state,
)


def install_claude_unit(runtime: Path, package: Path) -> Path:
    """Install a packaged daemon whose environment contains only its instance."""
    instance = _instance()
    provider_runtime_services('portal-claude-code.service')
    if (runtime != provider_entry('claude_runtime_current', instance)
            or package != provider_entry('claude_app_server_current', instance)):
        raise ValueError('Claude service requires the code-owned current runtime and package')
    _define('claude-code')
    provider_runtime_services('portal-claude-code.service')
    return _definition_path(_instance(), 'claude-code')


def _install_claude_backend(*, app_server_only: bool) -> Path:
    from management_portal.execution.providers import updates as updates
    from management_portal.execution.claude_app_server_package import stage_release

    instance = _instance()
    provider_runtime_services("portal-claude-code.service")
    runtime = updates.ClaudeRuntime()
    current = runtime.activation_link()
    sdk = runtime.selected_sdk(current)
    found = updates._claude_sdk(updates.venv_python(sdk))
    if found:
        root = stage_release(SOURCE_ROOT, current.parent, *found)
    elif app_server_only:
        raise RuntimeError("Claude Agent SDK runtime is missing")
    else:
        root = runtime.stage(runtime.available())
    unit = install_claude_unit(provider_entry("claude_runtime_current", instance), current)
    updates._link(current, root)
    return unit


def install_claude_backend(*, app_server_only: bool = False) -> Path:
    """The standard installer and onboarding share one serialized install owner."""
    from management_portal.execution.providers.updates import STATE_ROOT
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    with (STATE_ROOT / "claude-backend-install.lock").open("a+") as stream, lock_stream(stream):
        return _install_claude_backend(app_server_only=app_server_only)


def start_claude_service(*, wait_ready=None) -> None:
    _start_daemon('claude-code', lambda: _install_claude_backend(app_server_only=True), wait_ready=wait_ready)


def start_kimi_service(*, wait_ready=None) -> None:
    _start_daemon('kimi-code', lambda: _define('kimi-code'), wait_ready=wait_ready)


def _start_daemon(component, prepare_definition, *, wait_ready=None) -> None:
    from management_portal.execution.providers.updates import STATE_ROOT
    from management_common.instance_services import controller, unit_name
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    lock_name = component.removesuffix('-code') + '-backend-install.lock'
    with (STATE_ROOT / lock_name).open("a+") as stream, lock_stream(stream):
        instance = _instance()
        needs_listener = (component in {'kimi', 'kimi-code'}
                          and component not in instance.document['network'].get('listeners', {}))
        if not needs_listener and provider_runtime_services('portal-' + component + '.service'):
            if wait_ready:
                wait_ready()
            return
        created = not (component in instance.document['services']['components']
                       and _definition_path(instance, component).exists())
        if created or needs_listener:
            prepare_definition()
        instance = _instance()
        name = unit_name(instance, component)
        control = controller(instance)
        try:
            if sys.platform in {"win32", "darwin"}:
                control.start(name)
            else:
                # enable --now is idempotent; unlike restart it preserves running turns.
                _run("systemctl", "--user", "enable", "--now", name)
            if wait_ready:
                wait_ready()
        except Exception:
            control.stop(name)
            if created:
                _undefine(component)
            raise


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Install the local Claude daemon, reusing an existing SDK.")
    parser.add_argument("--app-server-only", action="store_true")
    args = parser.parse_args()
    unit = install_claude_backend(app_server_only=args.app_server_only)
    print(f"Claude Code backend installed: {unit}")


if __name__ == "__main__":
    main()
