"""Registration kinds and their native wire protocols."""
CHAT = "openai_chat"
RESPONSES = "openai_responses"
MESSAGES = "anthropic_messages"
CHAT_KIND = "openai_compatible_chat"
JEV_KIND = "typesafe_system_one"

KINDS = {CHAT_KIND: CHAT, RESPONSES: RESPONSES, MESSAGES: MESSAGES}
MODEL_API_KINDS = frozenset((*KINDS, JEV_KIND))
