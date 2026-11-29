"""Identity of this Web process, projected from the process configuration."""
import time
from management_common.runtime_configuration import configuration

_SERVER_STARTED_AT = time.time()


def deployment() -> str:
    return configuration().deployment


def build_id() -> str:
    return configuration().build_id or 'development'


def instance_name() -> str:
    return configuration().manifest.name


def service_name() -> str:
    component = 'dev-web' if deployment() == 'dev' else 'web'
    return configuration().manifest.service_name(component) + '.service'
