"""Relay marks for Family facades."""
from __future__ import annotations

import re

from management_portal.execution.chat.position_index import RELAYED_COPY_PATTERN

RELAY_REF = re.compile(RELAYED_COPY_PATTERN)


def relay_mark(facade_id: str, message_id: str) -> str:
    return f"{facade_id}/message/{message_id}"


def parse_relay_mark(business_ref: object) -> tuple[str, str] | None:
    match = RELAY_REF.fullmatch(str(business_ref or "").strip())
    return (match.group(1), match.group(2)) if match else None
