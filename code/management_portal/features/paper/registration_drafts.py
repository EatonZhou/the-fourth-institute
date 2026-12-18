"""Store and authorize registration drafts beneath the Paper library root."""
from . import metadata as paper_metadata
from pathlib import Path
import re

from management_common.principal.principal_core import is_user_or_resident
from management_common.actor_identity import same_actor
from .job_records import effect_guard
from . import store
from .records import _now
from .store import LOCK


def _validated_paper_registration_upload_id(upload_id: object) -> str:
    value = str(upload_id or "").strip()
    if not re.fullmatch(r"paper-upload-[0-9a-f]{12}", value):
        raise ValueError("invalid paper registration upload id")
    return value


def draft_root() -> Path:
    return store.PAPER_STORE.root / "_incoming" / "registration-drafts"


def _paper_registration_draft_dir(upload_id: object) -> Path:
    value = _validated_paper_registration_upload_id(upload_id)
    return draft_root() / value


def _paper_registration_draft_pdf(upload_id: object) -> Path:
    return _paper_registration_draft_dir(upload_id) / "paper.pdf"


def consumed_by(directory, upload_id):
    """Called with the upload writer lock held, before reserving a Paper ID."""
    from management_common.directory.paths import cleanup_location
    from management_common.directory.retention import RetentionStore

    retention = RetentionStore()
    with retention.database.read() as connection:
        row = connection.execute(
            f"SELECT category,owner_id FROM {retention.table} WHERE location=%s",
            (cleanup_location(directory),),
        ).fetchone()
    if row and row["category"] == "unused_upload" and row["owner_id"] == upload_id:
        return None
    if row and row["category"] == "object_data" and row["owner_id"]:
        return row["owner_id"]
    raise ValueError("Paper registration upload unavailable")


def _paper_registration_draft(upload_id: object, *, actor: str) -> dict:
    path = _paper_registration_draft_dir(upload_id)
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    if not path.is_dir() or get_directory_cleanup_store().pending_at(path):
        raise KeyError('paper registration upload has expired')
    draft = paper_metadata.read("draft", path, {})
    if not draft:
        raise KeyError("paper registration upload not found")
    if not is_user_or_resident(actor) or not same_actor(actor, draft.get("actor")):
        raise PermissionError("paper registration upload belongs to another principal")
    return draft


def _set_paper_registration_draft(upload_id: object, patch: dict) -> dict:
    path = _paper_registration_draft_dir(upload_id)
    with LOCK, paper_metadata.lock("draft", path), effect_guard():
        current = paper_metadata.read("draft", path, {})
        if not current:
            raise KeyError("paper registration upload not found")
        if current.get("status") not in {"queued", "running"}:
            return current
        updated = {**current, **patch, "updated_at": _now()}
        paper_metadata.write("draft", path, updated)
    return updated
