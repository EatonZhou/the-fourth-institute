from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ResidentDeliveryContext:
    """Trusted delivery provenance, separate from the caller's message fields."""

    lineage_id: str = ""
    business_ref: str = ""
    # A Family reply's source in the actual sender's Conversation, not the facade's.
    reply_source_message_id: str = ""
    channel: str = ""
    workflow_context: Any = None


CONTEXT_TEXT_FIELD = "context_text"
INSTRUCTION_SKILLS_FIELD = "instruction_skills"
WORKING_DIRECTORY_FIELD = "working_directory"
