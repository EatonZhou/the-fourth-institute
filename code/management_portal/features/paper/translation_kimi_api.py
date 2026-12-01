"""Server-selected Moonshot Model API recipe. Never accesses provider secrets."""
from dataclasses import asdict
from urllib.parse import urlsplit
from management_common.site.config import read_site_config
from ...execution.prompt.agent_prompt_context import material_task_instructions

RECIPE = 'reader-translation-moonshot-v1'
MODELS = frozenset({'kimi-k2.6', 'kimi-k2.5'})


class TranslationConfigurationUnavailable(RuntimeError):
    pass


def api_id():
    """The Moonshot Model API registration named in `deployment.kimi.provider_profile`."""
    return str(read_site_config().get('deployment', {}).get('kimi', {}).get('provider_profile', '')).strip()


def configuration(registry, instruction):
    api_name = api_id()
    if not api_name:
        raise TranslationConfigurationUnavailable('Moonshot translation API is not configured')
    try:
        entry = registry.get(api_name)
    except ValueError as exc:
        raise TranslationConfigurationUnavailable('Moonshot translation API is unavailable') from exc
    model = entry.get('default_model')
    enabled_models = {m.get('id') for m in entry.get('models', []) if m.get('enabled', True)}
    url = urlsplit(entry.get('base_url', ''))
    official_api = url.scheme == 'https' and url.hostname in {'api.moonshot.cn', 'api.moonshot.ai'}
    # The administrator can register the local HTTPS relay on a reserved port.
    try:
        local_relay = url.scheme == 'http' and url.hostname == '127.0.0.1' and 0 < (url.port or 0) < 1024
    except ValueError:
        local_relay = False
    if (entry.get('enabled') is False or entry.get('provider') != 'moonshot'
            or entry.get('kind') != 'openai_compatible_chat'
            or model not in MODELS or model not in enabled_models
            or not (official_api or local_relay)
            or url.username or url.password or url.query or url.fragment or url.path.rstrip('/') != '/v1'):
        raise TranslationConfigurationUnavailable('Moonshot translation registration is incompatible')
    defaults = entry.get('default_parameters') or {}
    if set(defaults) - {'temperature', 'top_p', 'max_tokens', 'thinking', 'stream'}:
        raise TranslationConfigurationUnavailable('Moonshot translation defaults are incompatible')
    # Version, origin, model and defaults participate in the private cache key.
    return dict(api_id=api_name, model=model, api_version=registry.configuration_revision(api_name),
        base_url=entry['base_url'], default_parameters=defaults,
        parameters={'thinking': {'type': 'disabled'}, 'max_tokens': 4096, 'stream': False},
        system_instructions=asdict(material_task_instructions(instruction)))
