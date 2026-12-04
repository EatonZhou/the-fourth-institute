"""Store and authorize registration drafts beneath the Paper library root."""
from pathlib import Path
import re

from management_common.principal.principal_core import is_user_or_resident
from .job_records import effect_guard
from . import store
from .records import _now
from .store import LOCK, _load_json, _write_json


def _validated_paper_registration_upload_id(upload_id: object) -> str:
    value = str(upload_id or "").strip()
    if not re.fullmatch(r"paper-upload-[0-9a-f]{12}", value):
        raise ValueError("invalid paper registration upload id")
    return value


def _paper_registration_draft_dir(upload_id: object) -> Path:
    value = _validated_paper_registration_upload_id(upload_id)
    return store.PAPER_STORE.root / "_incoming" / "registration-drafts" / value


def _paper_registration_draft_pdf(upload_id: object) -> Path:
    return _paper_registration_draft_dir(upload_id) / "paper.pdf"


def _paper_registration_draft_state_path(upload_id: object) -> Path:
    return _paper_registration_draft_dir(upload_id) / "draft.json"


def _paper_registration_draft(upload_id: object, *, actor: str) -> dict:
    path = _paper_registration_draft_state_path(upload_id)
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    if get_directory_cleanup_store().pending_at(path.parent):
        raise KeyError('paper registration upload has expired')
    draft = _load_json(path, {})
    if not draft:
        raise KeyError("paper registration upload not found")
    if not is_user_or_resident(actor):
        raise PermissionError("paper registration upload needs a User or Resident")
    return draft


def _set_paper_registration_draft(upload_id: object, patch: dict) -> dict:
    path = _paper_registration_draft_state_path(upload_id)
    from management_portal.runtime.shared_state import exclusive_file_lock
    with LOCK, exclusive_file_lock(path.with_suffix(".lock")), effect_guard():
        current = _load_json(path, {})
        if not current:
            raise KeyError("paper registration upload not found")
        if current.get("status") not in {"queued", "running"}:
            return current
        updated = {**current, **patch, "updated_at": _now()}
        _write_json(path, updated)
    return updated
