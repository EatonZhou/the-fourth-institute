"""Explicit process ports for tests; conftest restores the process after each case."""
from dataclasses import replace
from pathlib import Path
from management_common.runtime_configuration import bind_configuration, configuration


def configure_runtime(**changes):
    bind_configuration(replace(configuration(), **changes))


def configure_service_mode(owner, mode):
    local = configuration().local_services - {owner}
    if mode == 'local':
        local = local | {owner}
    component = configuration().component
    if component == owner and mode == 'client':
        component = ''
    configure_runtime(local_services=frozenset(local), component=component)


def configure_socket(owner, path):
    paths = dict(configuration().socket_paths)
    if path is None:
        paths.pop(owner, None)
    else:
        paths[owner] = Path(path)
    configure_runtime(socket_paths=tuple(paths.items()))


def configure_option(name, value):
    options = dict(configuration().options)
    if value is None:
        options.pop(name, None)
    else:
        options[name] = str(value)
    configure_runtime(options=tuple(options.items()))


def configured_runtime(**changes):
    from management_common.runtime_configuration import using_configuration
    return using_configuration(replace(configuration(), **changes))


def configured_option(name, value):
    options = {**dict(configuration().options), name: str(value)}
    return configured_runtime(options=tuple(options.items()))


def configure_instance_name(name):
    manifest = configuration().manifest
    configure_runtime(instance=replace(manifest, document={**manifest.document, 'name': name}))
