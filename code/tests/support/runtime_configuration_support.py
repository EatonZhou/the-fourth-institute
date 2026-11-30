"""Explicit process ports for tests; conftest restores the process after each case."""
import os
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


BIND_CHILD_DATABASE = (
    "from tests.support.runtime_configuration_support import bind_child_database\n"
    "bind_child_database()\n"
)


def child_database_environment() -> dict[str, str]:
    """Pass the selected isolated database to a fresh test interpreter."""
    current = configuration()
    assert current.database_url and current.database_namespace.startswith("pytest_")
    return {
        **os.environ,
        "TFI_PYTEST_CHILD_DATABASE_URL": current.database_url,
        "TFI_PYTEST_CHILD_DATABASE_NAMESPACE": current.database_namespace,
        "TFI_PYTEST_CHILD_RESOURCE_SCHEMA": current.resource_schema,
    }


def bind_child_database() -> None:
    """Recreate the parent database port explicitly in a child test process."""
    configure_runtime(
        database_url=os.environ["TFI_PYTEST_CHILD_DATABASE_URL"],
        database_namespace=os.environ["TFI_PYTEST_CHILD_DATABASE_NAMESPACE"],
        resource_schema=os.environ.get("TFI_PYTEST_CHILD_RESOURCE_SCHEMA", configuration().resource_schema),
    )
