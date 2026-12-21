"""Assemble Reader adapters without handing them the task owner."""

from management_common.runtime_configuration import configuration as process_configuration

from .translation_engines import ChatEngine, EngineSet, FlashEngine, GoogleEngine, RequestBudget, deepseek_configuration
from .translation_google import GoogleTransport
from .translation_kimi_api import configuration as kimi_api_configuration


def reader_engines(*, google, deepseek, kimi, google_timeout=3.0, chat_timeout=60.0):
    if not .01 <= google_timeout <= 30 or not 1 <= chat_timeout <= 300:
        raise ValueError('invalid translation request budget')
    # Both keys are cache material even for fixed-mode requests. The original
    # model budget also applies to Moonshot in previously admitted descriptors.
    chat = RequestBudget('deepseek_timeout', chat_timeout)
    return EngineSet(
        by_name={
            'google': GoogleEngine(google, RequestBudget('google_timeout', google_timeout)),
            'deepseek': FlashEngine('DeepSeek', deepseek, chat),
            'kimi': ChatEngine('Kimi', kimi, chat),
        },
        timing_fields=('google_request_ms',),
    )


def production_engines(authenticate):
    from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry

    def deepseek(context):
        authenticate(context)
        return deepseek_configuration(shared_ai_provider_registry)

    return reader_engines(
        google=GoogleTransport(),
        google_timeout=float(process_configuration().option('PORTAL_PAPER_GOOGLE_TIMEOUT_SECONDS')),
        deepseek=deepseek,
        kimi=lambda context: kimi_api_configuration(shared_ai_provider_registry),
    )
