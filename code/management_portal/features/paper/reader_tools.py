"""Paper Reader business operations. The document bytes use the ranged PDF route."""
from dataclasses import asdict
import json
import time

from management_portal.hatg.contracts import InstructionError
from management_portal.web.page_api_auth import authorize
from .page_tools import caller_auth
from .reader_annotations import Conflict, MAX_BYTES


def reader_context(inv):
    context = caller_auth(inv)
    if authorize(context) != inv.argument("expected_principal"):
        raise InstructionError("instruction.conflict", "Account changed; reopen Reader")
    return context


def limit_payload(value, limit):
    if len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) > limit:
        raise InstructionError("instruction.payload_too_large", "request limit")


def reader_operation(inv):
    from .reader_service import production_service
    reader_context(inv)
    service = production_service()
    try:
        if inv.name == "OpenPaperReader":
            paper_id = inv.argument("paper_id")
            limit_payload({"paper_id": paper_id}, MAX_BYTES)
            return service.open(inv.caller, paper_id, include_annotations=False)
        if inv.name == "ReadPaperAnnotations":
            return service.read(inv.caller, inv.argument("document"))
        batch = inv.argument("batch")
        limit_payload(batch, MAX_BYTES)
        return service.commit(inv.caller, batch)
    except Conflict as exc:
        raise InstructionError("instruction.version_conflict", str(exc)) from exc


def replay_annotation_commit(inv, references):
    """Check current document access before returning the original acknowledgement."""
    from .reader_service import production_service

    reader_context(inv)
    batch = inv.argument("batch")
    document = {key: batch[key] for key in ("paper_id", "attachment_id", "attachment_version")}
    try:
        attachment = production_service().resolve_attachment(inv.caller, document)
        if asdict(attachment) != document:
            raise Conflict("attachment descriptor mismatch")
    except Conflict as exc:
        raise InstructionError("instruction.version_conflict", str(exc)) from exc
    return {**references, "document": document}


def translation_operation(inv):
    from .translation_kimi_api import TranslationConfigurationUnavailable
    from .translation_service import production_service
    started = time.monotonic()
    context = reader_context(inv)
    service = production_service()
    try:
        if inv.name == "GetPaperReaderTranslation":
            value = service.get(context, inv.argument("task_id"))
        elif inv.name == "CancelPaperReaderTranslation":
            value = service.cancel(context, inv.argument("task_id"))
        else:
            data = dict(inv.argument("request"))
            limit_payload(data, 32768)
            refresh = data.pop("refresh", False)
            if set(data) != {"operation_id", "text", "source_language", "target_language", "mode", "document"}:
                raise ValueError("Invalid translation request")
            op = data.pop("operation_id")
            value = service.request(context, operation_id=op, request=data, refresh=refresh)
    except Conflict as exc:
        raise InstructionError("instruction.conflict", "Operation or document changed") from exc
    except TranslationConfigurationUnavailable as exc:
        raise InstructionError("instruction.owner_unavailable", "Selected translation API configuration unavailable") from exc
    except FileNotFoundError as exc:
        raise InstructionError("instruction.not_found", "Translation document missing") from exc
    except (KeyError, ValueError, PermissionError):
        raise
    except TypeError as exc:
        raise ValueError("Invalid translation request") from exc
    except Exception as exc:
        raise InstructionError("instruction.owner_unavailable", "Translation service temporarily unavailable") from exc
    return {**value, "task_total_ms": value.get("total_ms"), "total_ms": (time.monotonic() - started) * 1000}


HANDLERS = {
    "OpenPaperReader": reader_operation,
    "ReadPaperAnnotations": reader_operation,
    "CommitPaperAnnotations": reader_operation,
    "RequestPaperReaderTranslation": translation_operation,
    "CancelPaperReaderTranslation": translation_operation,
    "GetPaperReaderTranslation": translation_operation,
}
