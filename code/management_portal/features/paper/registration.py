"""Adding papers: registration with an uploaded PDF and its metadata draft, and replacing or deleting a paper's PDF."""

from __future__ import annotations
from . import metadata as paper_metadata

import logging
from contextlib import nullcontext
import os
from pathlib import Path
import secrets
import tempfile

from . import task_admission
from .job_records import claimed
from .page_access import require_read, require_update
from .reader_documents import reader_gate
from .registration_drafts import (
    _paper_registration_draft, _paper_registration_draft_dir, _paper_registration_draft_pdf,
    _set_paper_registration_draft, consumed_by, draft_root,
)
from management_portal.features.paper.assets import _start_assets_task
from management_portal.features.paper.detail import get_paper_detail
from management_portal.features.paper.pdf import _extract_pdf_text_file, _has_pdf_header
from management_portal.features.paper.records import _is_url, _now, _project_ids_from_paper
from management_portal.features.paper.registration_metadata import _ai_paper_registration_metadata, _deterministic_paper_registration_metadata, _heuristic_paper_registration_classification, _identifier_paper_registration_metadata
from management_portal.features.paper.store import LOCK, PAPER_STORE, _paper_store_file, _safe_file_path, _update_paper_fields, _validate_local_pdf_source
from management_portal.features.paper.summaries import _start_summary_task

LOGGER = logging.getLogger(__name__)

PAPER_PDF_UPLOAD_MAX_BYTES = 512 * 1024 * 1024


def _enqueue_registration_tasks(connection, paper_id, actor):
    _start_summary_task(paper_id, actor=actor, connection=connection)
    _start_assets_task(paper_id, actor=actor, connection=connection)


def register_paper(payload: dict, actor: str, *, operation_id: str = "") -> dict:
    """Register or relate a Paper; callers retain an explicit key for retries.

    An omitted key starts a new creation operation. Literature matching still
    relates an already held Paper independently of request identity.
    """
    clean_payload = dict(payload)
    upload_id = str(clean_payload.pop("registration_upload_id", "") or "").strip()
    draft = _paper_registration_draft(upload_id, actor=actor) if upload_id else {}
    staged_pdf = _paper_registration_draft_pdf(upload_id) if upload_id else None
    if staged_pdf and not staged_pdf.is_file():
        raise FileNotFoundError("uploaded registration PDF not found")
    draft_metadata = draft.get("metadata") if isinstance(draft.get("metadata"), dict) else {}
    for key in (
        "title", "authors", "venue", "year", "session", "abstract", "tags", "workload",
        "platform", "architecture", "optimization", "doi", "arxiv",
    ):
        # Only omitted fields inherit extraction defaults. An explicit empty
        # value is a user correction, including while extraction is running.
        if key not in clean_payload:
            clean_payload[key] = draft_metadata.get(key)
    # The manifest accepts both flat and structured associations, including
    # extraction defaults. Check the effective targets at their common owner.
    projects = set(_project_ids_from_paper(clean_payload))
    relations = clean_payload.get("relations")
    if isinstance(relations, dict):
        projects.update(str(r["project_id"]).strip() for r in relations.get("projects") or []
                        if isinstance(r, dict) and str(r.get("project_id") or "").strip())
    if projects:
        require_update(actor, *projects)
    for key in ("pdf_path", "analysis_path"):
        local = _safe_file_path(str(clean_payload.get(key) or ""))
        if local and local.is_relative_to(draft_root().resolve()):
            raise PermissionError("Use the registration upload ID for a private draft")
    if staged_pdf:
        clean_payload["pdf_path"] = str(staged_pdf)
    pdf_source = str(clean_payload.get("pdf_path") or "").strip()
    _validate_local_pdf_source(pdf_source)
    from management_portal.resources.directory.registrations import directory_writer
    from management_common.upload.retention import consumed, upload_write_lock
    gate = upload_write_lock(staged_pdf.parent) if staged_pdf else nullcontext()
    with gate, LOCK:
        # An existing creation operation owns its original identity and input.
        # Only a new operation performs the library's literature deduplication.
        retry = PAPER_STORE.creation_paper_id(clean_payload, actor, operation_id)
        owner = consumed_by(staged_pdf.parent, upload_id) if staged_pdf else None
        if owner:
            if retry != owner:
                raise ValueError("Registration upload already consumed")
            require_read(actor, owner)
            return get_paper_detail(owner)
        completed = False
        if retry:
            from management_portal.resources.registry_store import get_registry_store
            completed = get_registry_store().get("paper", retry) is not None
            if completed:
                require_read(actor, retry)
        reused = '' if retry else PAPER_STORE.find_existing_id(clean_payload)
        if reused:
            require_update(actor, reused)

        def on_registered(connection, paper_id, principal):
            if staged_pdf:
                consumed(staged_pdf.parent, owner_id=paper_id, connection=connection)
            _enqueue_registration_tasks(connection, paper_id, principal)

        paper = (PAPER_STORE.relate_existing(reused, clean_payload, actor) if reused
                 else PAPER_STORE.register(clean_payload, actor, operation_id=operation_id, on_registered=on_registered))
        paper_id = str(paper.get("id") or "")
        # New packages consume their upload in the registration transaction.
        # Relating an existing package has no new registration callback.
        with directory_writer('paper') as writer:
            current_pdf = _paper_store_file(paper, "pdf")
            if staged_pdf and (not current_pdf or not current_pdf.is_file()):
                found = PAPER_STORE.manifest_for_paper_id(paper_id)
                if not found:
                    raise KeyError("paper store manifest not found")
                manifest_path, manifest = found
                paper_dir = PAPER_STORE.paper_dir_from_manifest(manifest, manifest_path)
                target = paper_dir / "paper.pdf"
                PAPER_STORE.ingest_file(str(staged_pdf), target, require_pdf=True)
                paper = PAPER_STORE.update_paper(
                    paper_id,
                    {"pdf_path": str(target), "status": "registered"},
                ) or paper
            if staged_pdf and (reused or completed):
                # A pre-existing, already committed creation may still need
                # the upload transition if its former worker stopped here.
                consumed(staged_pdf.parent, owner_id=paper_id, connection=writer.connection)
            elif not staged_pdf and pdf_source and not _is_url(pdf_source) and current_pdf and current_pdf.is_file():
                from management_portal.resources.upload_consumption import consume_file
                consume_file(Path(pdf_source), owner_id=paper_id, connection=writer.connection)
            if reused and staged_pdf:
                _enqueue_registration_tasks(writer.connection, paper_id, actor)
    return get_paper_detail(paper["id"])


def _validated_pdf_upload(payload: dict) -> tuple[bytes, str]:
    data = payload.get("data_bytes")
    filename = str(payload.get("filename") or "paper.pdf").strip()
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise ValueError("pdf file required")
    if len(data) > PAPER_PDF_UPLOAD_MAX_BYTES:
        raise ValueError("pdf file is too large")
    if filename and not filename.lower().endswith(".pdf"):
        raise ValueError("uploaded file must be a PDF")
    pdf = bytes(data)
    if not _has_pdf_header(pdf):
        raise ValueError("uploaded file does not look like a PDF")
    return pdf, filename or "paper.pdf"


def _public_paper_registration_draft(draft: dict) -> dict:
    return {
        key: draft.get(key)
        for key in (
            "upload_id", "filename", "status", "step", "created_at", "updated_at",
            "metadata", "warnings", "error", "usage",
        )
        if draft.get(key) not in (None, "")
    }


def create_paper_registration_draft(payload: dict, actor: str) -> dict:

    pdf, filename = _validated_pdf_upload(payload)
    upload_id = f"paper-upload-{secrets.token_hex(6)}"
    draft_dir = _paper_registration_draft_dir(upload_id)
    from datetime import datetime, timezone
    from management_common.directory.retention import RetentionStore
    created_at = _now()
    RetentionStore().declare(draft_dir, category='unused_upload', owner_id=upload_id,
                             created_at=datetime.fromtimestamp(created_at, timezone.utc))
    draft_dir.mkdir(parents=True, exist_ok=False)
    _paper_registration_draft_pdf(upload_id).write_bytes(pdf)
    draft = {
        "schema": "tfi.paper_registration_draft",
        "upload_id": upload_id,
        "filename": filename,
        "actor": str(actor or ""),
        "status": "queued",
        "step": "queued",
        "created_at": created_at,
        "updated_at": _now(),
        "metadata": {},
        "warnings": [],
        "error": "",
        "usage": {},
    }
    with paper_metadata.lock("draft", draft_dir) as connection:
        task_admission.enqueue("registration-draft", upload_id, {"actor": actor}, connection=connection)
        paper_metadata.write("draft", draft_dir, draft, connection=connection)
    return _public_paper_registration_draft(
        _paper_registration_draft(upload_id, actor=actor)
    )


def run_draft(upload_id, payload):
    directory = _paper_registration_draft_dir(upload_id)
    if not directory.is_dir():
        return
    draft = paper_metadata.read("draft", directory, {})
    if draft.get("status") == "queued" and draft.get("actor") == payload.get("actor"):
        _run_paper_registration_draft(upload_id)
    elif draft.get("status") in {"queued", "running"}:
        expire_draft(upload_id, payload, "Metadata submission could not be confirmed")


def expire_draft(upload_id, payload, reason):
    draft = paper_metadata.read("draft", _paper_registration_draft_dir(upload_id), {})
    if draft.get("status") in {"queued", "running"}:
        _set_paper_registration_draft(upload_id, {"status": "error", "step": "error", "error": str(reason)})


def get_paper_registration_draft(upload_id: str, actor: str) -> dict:
    return _public_paper_registration_draft(
        _paper_registration_draft(upload_id, actor=actor)
    )


def _run_paper_registration_draft(upload_id: str) -> dict:
    draft = paper_metadata.read("draft", _paper_registration_draft_dir(upload_id), {})
    if not draft:
        raise KeyError("paper registration upload not found")
    with claimed("paper-registration-draft", upload_id) as attempt:
        if attempt is None:
            return _public_paper_registration_draft(draft)
        return _extract_registration_draft(upload_id, draft)


def _extract_registration_draft(upload_id, draft):
    pdf_path = _paper_registration_draft_pdf(upload_id)
    warnings: list[str] = []
    _set_paper_registration_draft(upload_id, {
        "status": "running",
        "step": "extracting PDF text",
        "error": "",
    })
    text_path = _paper_registration_draft_dir(upload_id) / "pdf.txt"
    try:
        pdf_text = _extract_pdf_text_file(pdf_path, cache_path=text_path)
    except Exception as exc:
        pdf_text = ""
        warnings.append(f"PDF text extraction failed: {exc}")
    metadata = _deterministic_paper_registration_metadata(
        pdf_path,
        filename=str(draft.get("filename") or "paper.pdf"),
        pdf_text=pdf_text,
    )
    identifier_metadata = _identifier_paper_registration_metadata(metadata)
    for key, value in identifier_metadata.items():
        if value not in (None, "", []):
            metadata[key] = value
    usage = {}
    _set_paper_registration_draft(upload_id, {
        "status": "running",
        "step": "extracting metadata",
        "metadata": metadata,
    })
    core_metadata_ready = all(
        str(metadata.get(key) or "").strip()
        for key in ("title", "authors", "year", "abstract")
    )
    if not pdf_text.strip():
        warnings.append("PDF contains no extractable text")
    else:
        heuristic_metadata = _heuristic_paper_registration_classification(metadata, pdf_text)
        for key, value in heuristic_metadata.items():
            if value:
                metadata[key] = value
        _set_paper_registration_draft(upload_id, {
            "status": "running",
            "step": "refining semantic classification",
            "metadata": metadata,
        })
        try:
            # Identifier services provide reliable bibliography, but not Portal's
            # semantic classification fields. Keep the trusted fields and still
            # run one bounded enrichment pass over the abstract/body excerpt.
            ai_source_text = pdf_text
            if identifier_metadata and core_metadata_ready:
                ai_source_text = (
                    "Known authoritative metadata:\n"
                    f"Title: {metadata.get('title') or ''}\n"
                    f"Authors: {metadata.get('authors') or ''}\n"
                    f"Venue: {metadata.get('venue') or ''}\n"
                    f"Year: {metadata.get('year') or ''}\n"
                    f"Abstract: {metadata.get('abstract') or ''}\n\n"
                    f"PDF body excerpt:\n{pdf_text[:20_000]}"
                )
            ai_metadata, usage = _ai_paper_registration_metadata(
                ai_source_text,
                actor=str(draft.get("actor") or ""),
                upload_id=upload_id,
            )
            for key, value in ai_metadata.items():
                if value in (None, "", []):
                    continue
                if key in {"tags", "workload", "platform", "architecture", "optimization"}:
                    metadata[key] = value
                elif identifier_metadata.get(key) in (None, "", []):
                    metadata[key] = value
        except Exception as exc:
            warnings.append(f"AI metadata extraction failed: {exc}")
    status = "done" if metadata.get("title") and (metadata.get("authors") or metadata.get("abstract")) else "partial"
    result = _set_paper_registration_draft(upload_id, {
        "status": status,
        "step": "ready",
        "metadata": metadata,
        "warnings": warnings,
        "usage": usage,
        "error": "",
    })
    return _public_paper_registration_draft(result)


def _pdf_mutation_target(paper_id, actor):
    require_update(actor, paper_id)
    found = PAPER_STORE.manifest_for_paper_id(paper_id)
    if not found:
        raise KeyError("paper store manifest not found")
    manifest_path, manifest = found
    directory = PAPER_STORE.paper_dir_from_manifest(manifest, manifest_path)
    root = directory.resolve()
    if PAPER_STORE.items_root.resolve() not in root.parents or directory.is_symlink():
        raise ValueError("refusing to modify PDF outside Paper items")
    paths = [root / name for name in ("paper.pdf", "text/pdf.raw.txt", "text/pdf.clean.txt")]
    if any(path.resolve() != path for path in paths):
        raise ValueError("refusing to modify linked Paper files")
    return manifest, paths


def _replace_pdf(target, data):
    """Existing ranged responses must continue reading the inode they opened."""
    from management_common.file.permissions import prepare_atomic_permissions

    target.parent.mkdir(parents=True, exist_ok=True)
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o664
    descriptor, name = tempfile.mkstemp(dir=target.parent, prefix=".paper-")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            prepare_atomic_permissions(temporary, target, mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def upload_paper_pdf(payload: dict, actor: str) -> dict:
    paper_id = str(payload.get("paper_id") or "").strip()
    if not paper_id:
        raise ValueError("paper_id required")
    data, _filename = _validated_pdf_upload(payload)
    with LOCK, reader_gate(paper_id):
        manifest, (target, *derived) = _pdf_mutation_target(paper_id, actor)
        _replace_pdf(target, data)
        fields = {"pdf_path": str(target)}
        if str(manifest.get("status") or "").strip() == "pdf-missing":
            fields["status"] = "registered"
        updated = _update_paper_fields(paper_id, fields)
        for path in derived:
            path.unlink(missing_ok=True)
    updated_id = str(updated.get("id") or paper_id)
    _start_assets_task(updated_id, actor=actor)
    return get_paper_detail(updated_id)


def delete_paper_pdf(payload: dict, actor: str) -> dict:
    paper_id = str(payload.get("paper_id") or "").strip()
    if not paper_id:
        raise ValueError("paper_id required")
    with LOCK, reader_gate(paper_id):
        _, paths = _pdf_mutation_target(paper_id, actor)
        deleted_paths = []
        for path in paths:
            if path.exists():
                path.unlink()
                deleted_paths.append(str(path))
        updated = _update_paper_fields(paper_id, {"pdf_path": "", "status": "pdf-missing"})
    detail = get_paper_detail(str(updated.get("id") or paper_id))
    detail["pdf_delete"] = {
        "deleted": True,
        "deleted_paths": deleted_paths,
        "deleted_by": actor,
    }
    return detail
