"""Terms and receipts shared by temporary grants and user authorization."""
from __future__ import annotations

from typing import Any

from .engine.model import Entry
from .personal_ama import party

DEFAULT_SECONDS = 24 * 3600
MAX_SECONDS = 7 * 24 * 3600


class LoanRefused(PermissionError):
    pass


def party_key(principal: str) -> str:
    """Who ``principal`` acts as: the owner of a personal AMA's Resident, otherwise itself."""
    return party(principal).casefold()


def valid_seconds(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 60 <= value <= MAX_SECONDS:
        raise ValueError(f"有效期为 60 至 {MAX_SECONDS} 秒")
    return value


def credential(loan: Entry) -> dict[str, Any]:
    """Describe a live grant without mistaking its storage deadline for task completion.

    The engine's expires_at remains the hard cutoff for both kinds of grant.
    A task can end earlier at an unknown time; a receipt cannot promise that
    the grant will survive until that cutoff (or a later background call).
    """
    value = {"credential_id": loan.entry_id, "principal_id": loan.p, "a": loan.a, "resource_id": loan.r,
             "issued_by": loan.issued_by, "issued_at": loan.issued_at,
             "state": "inactive" if loan.disabled else "active",
             "lifetime": "task" if loan.message_id else "duration",
             "deadline_at": loan.expires_at, "expires_at": None if loan.message_id else loan.expires_at}
    if loan.message_id:
        value["message_id"] = loan.message_id
    return value
