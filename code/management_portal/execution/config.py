from __future__ import annotations
from management_common.runtime_configuration import configuration

from pathlib import Path

from management_common.instance_manifest import load, instance_runtime_root


def instance_name() -> str:
    return load().name


def execution_service_socket() -> Path:
    return configuration().service_socket('execution')


def execution_state_root() -> Path:
    # Activity and Harness artifacts are retained application data.
    from management_common.portal_paths import path
    return path('features') / 'execution'
