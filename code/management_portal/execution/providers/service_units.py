#!/usr/bin/env python3
"""Provider service units: Codex app-server instances and the Claude backend.

Provider daemons and account hosts are components registered in the selected
instance's manifest. Their definitions are created, verified and removed only
through management_common.instance_services, which checks that a definition selects this
same instance; nothing here operates a service outside that inventory.
"""
from __future__ import annotations

import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[3]
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))
sys.dont_write_bytecode = True

from management_portal.execution.providers.unit_control import (
    _instance as _instance,
    install_claude_unit as install_claude_unit,
    start_daemon,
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


def install_claude_backend(*, app_server_only: bool = False) -> Path:
    from management_portal.execution.providers.updates import install_claude_backend as install
    return install(app_server_only=app_server_only)


def start_claude_service(*, wait_ready=None) -> None:
    from management_portal.execution.providers.updates import start_claude_service as start
    start(wait_ready=wait_ready)


def start_kimi_service(*, wait_ready=None) -> None:
    from management_portal.execution.providers.updates import STATE_ROOT
    start_daemon("kimi-code", lambda: _define("kimi-code"), state_root=STATE_ROOT, wait_ready=wait_ready)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Install the local Claude daemon, reusing an existing SDK.")
    parser.add_argument("--app-server-only", action="store_true")
    args = parser.parse_args()
    unit = install_claude_backend(app_server_only=args.app_server_only)
    print(f"Claude Code backend installed: {unit}")


if __name__ == "__main__":
    main()
