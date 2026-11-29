from management_common.runtime_configuration import configuration


def nats_url() -> str:
    return configuration().nats_url


def nats_client_name(component: str) -> str:
    clean = str(component or 'portal').strip().replace(' ', '-')
    return f'tfi-{configuration().manifest.instance_id}-{clean}'


def nats_enabled() -> bool:
    return configuration().notifications_enabled
