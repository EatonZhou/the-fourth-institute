"""Registration kinds and their native wire protocols."""
from typing import Any


CHAT = "openai_chat"
RESPONSES = "openai_responses"
MESSAGES = "anthropic_messages"
CHAT_KIND = "openai_compatible_chat"
JEV_KIND = "typesafe_system_one"

KINDS = {CHAT_KIND: CHAT, RESPONSES: RESPONSES, MESSAGES: MESSAGES}
MODEL_API_KINDS = frozenset((*KINDS, JEV_KIND))

# Options a registration may declare per protocol; chat follows ``kind``.
DECLARED_PROTOCOL_OPTIONS = {"openai_chat": frozenset({"supports_prompt_cache_key"}), "openai_responses": frozenset(),
                             "anthropic_messages": frozenset({"base_url", "auth"}),
                             "google_genai": frozenset({"base_url"})}


def declares_protocols(item: dict[str, Any]) -> bool:
    return isinstance(item.get("protocols"), dict)


def harness_protocols(item: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Native upstream protocols, without claiming adapter capabilities.

    The primary protocol follows kind; others are declared. A DeepSeek
    registration that declares nothing keeps its historical Anthropic route.
    """
    primary = KINDS.get(item.get("kind"))
    chat = primary == "openai_chat"
    protocols: dict[str, dict[str, Any]] = {primary: {}} if primary else {}
    if declares_protocols(item):
        protocols.update({str(name): dict(options or {}) for name, options in item["protocols"].items()
                          if name in DECLARED_PROTOCOL_OPTIONS})
    elif chat and item.get("provider") == "deepseek":
        protocols["anthropic_messages"] = {}
    return protocols
