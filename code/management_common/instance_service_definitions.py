"""Render an instance's complete service inventory without changing the host."""
from __future__ import annotations

import importlib
from pathlib import Path


from management_common.instance.manifest import InstanceManifest
from management_common.service.components import ORDER, component_dependencies, is_builtin

def components(instance: InstanceManifest) -> tuple[str, ...]:
    registered = instance.document['services']['components']
    return tuple(c for c in ORDER if c in registered) + tuple(sorted(set(registered) - set(ORDER)))


def dependencies(instance: InstanceManifest, component: str) -> tuple[str, ...]:
    """Stable process ordering; registering an account does not rewrite other units."""
    required = component_dependencies(component)
    return tuple(name for name in required if name in instance.document['services']['components'])


def missing_launchers(instance: InstanceManifest) -> list[str]:
    return [c for c in components(instance) if not is_builtin(c) and instance.service_program(c) is None]


def render(instance: InstanceManifest, platform: str, *, windows_mode='user', windows_account='') -> dict[str, str]:
    if platform not in {'linux', 'macos', 'windows'}:
        raise ValueError('Unsupported service platform')
    adapter = importlib.import_module('management_common.tfi_release_platform_' + platform)
    selected = components(instance)
    options = {'mode': windows_mode, 'account': windows_account} if platform == 'windows' else {}
    definitions = {}
    for component in selected:
        name = instance.service_name(component) + ('' if platform == 'windows' else '.service')
        filename = adapter.unit_path(Path('.'), name).name
        definitions[filename] = adapter.manifest_unit_text(instance, component, **options)
    return definitions
