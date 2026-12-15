"""Invoke the persistent-report owners with the authenticated caller."""
import json
from management_portal.hatg.contracts import InstructionError, not_found
from management_portal.resources.errors import ResourceVersionConflict
from . import revision_actions, review
from .persistent_media import PersistentMedia
from .store import ReportStore


OWNER = "web"


def page_operation(operation):
    """Use the same active-principal check as the retained HTTP routes, including on replay."""
    from functools import wraps

    @wraps(operation)
    def authorized(inv, receipt=None):
        from management_common.principal.principal_core import actor_principal
        from management_portal.web import page_api_auth

        principal = actor_principal(inv.caller)
        page_api_auth.authorize({"type": {"user": "user", "resident": "agent"}.get(principal.kind),
                                 "id": principal.id, "lineage_id": inv.argument("lineage_id")})
        try:
            return operation(inv) if receipt is None else operation(inv, receipt)
        except ResourceVersionConflict as exc:
            # A replay reads an already committed revision, even if its source has since changed.
            raise InstructionError("instruction.version_conflict", str(exc), details=exc.as_dict(),
                                   commit_state="committed" if receipt is not None else "not_committed") from exc
    return authorized


def origin(inv):
    try:
        return {"report": ReportStore().origin(inv.caller, inv.argument("origin_key"))}
    except FileNotFoundError as exc:
        raise not_found(str(exc)) from exc


def validate(inv):
    return {"validation": revision_actions.validate_sources(inv.caller, report_id=inv.argument("report_id"),
                                                            revision=inv.argument("revision"))}


def new_revision(result):
    return {"revision": result["revision"], "reference": result["reference"]}


def refresh(inv):
    changes = {key: inv.arguments[key] for key in ("expected_revision", "quality", "content") if key in inv.arguments}
    payload = {"report_id": inv.argument("report_id"), **changes}
    if len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) > 131072:
        raise ValueError("汇报修订请求超过 128 KiB")
    return new_revision(revision_actions.refresh(payload["report_id"], inv.caller, changes))


def attach(inv):
    return new_revision(revision_actions.attach(inv.argument("report_id"), inv.caller,
                                                inv.argument("expected_revision"), inv.argument("address")))


def media(inv):
    service = PersistentMedia(ReportStore())
    target = inv.argument("report_id"), inv.argument("revision"), inv.caller
    quality = inv.argument("quality", "medium")
    if inv.name == "StartReportMedia":
        result = service.start(*target, quality=quality, retry=inv.argument("retry", False))
    elif inv.name == "CancelReportMedia":
        result = service.cancel(*target, quality=quality)
    else:
        result = service.status(*target, quality=quality)
    return {"media": result}


def submit_review(inv):
    return {"review": revision_actions.submit_review(inv.argument("report_id"), inv.argument("revision"),
                                                     inv.caller, video=inv.argument("video", False))}


def replay(inv, receipt):
    store = ReportStore()
    identifier = inv.argument("report_id")
    store.authorize(inv.caller, "UpdateResource", identifier)
    if inv.name in ("RefreshReportRevision", "AttachReportPresentation"):
        return new_revision(store.response(identifier, inv.caller, receipt["revision"]))
    revision = inv.argument("revision")
    service = PersistentMedia(store)
    if inv.name == "SubmitReportReview":
        video = service.status(identifier, revision, inv.caller, quality="high",
                               include_review=False) if inv.argument("video", False) else None
        if inv.argument("video", False) and (not video or video.get("status") != "ready"):
            raise ValueError("请先生成固定视频")
        return {"review": review.status(store, identifier, revision, inv.caller, media=video)}
    return {"media": service.status(identifier, revision, inv.caller, quality=inv.argument("quality", "medium"))}


def explanation_report(inv, *, register=False):
    from .explanations import ExplanationReports

    reports = ExplanationReports(ReportStore())
    package = {key: inv.argument(key) for key in ("address", "sha256") if key in inv.arguments}
    return (reports.register if register else reports.lookup)(package, inv.caller)


HANDLERS = {
    "ResolveExplanationReport": explanation_report,
    "RegisterExplanationReport": lambda inv: explanation_report(inv, register=True),
    "GetReportByOrigin": origin, "ValidateReportSources": validate, "RefreshReportRevision": refresh,
    "AttachReportPresentation": attach, "SubmitReportReview": submit_review, "GetReportMedia": media,
    "StartReportMedia": media, "CancelReportMedia": media,
}
HANDLERS = {name: page_operation(operation) for name, operation in HANDLERS.items()}
REPLAY_VIEWS = dict.fromkeys(("RefreshReportRevision", "AttachReportPresentation", "SubmitReportReview",
                              "StartReportMedia", "CancelReportMedia"), page_operation(replay))


def replay_registration(inv, refs):
    # Old receipts were issued only for explicit versions. Never look up a newer source on replay.
    if "report_id" not in refs and inv.argument("sha256"):
        return explanation_report(inv)
    return ReportStore().response(refs["report_id"], inv.caller, refs["revision"])


REPLAY_VIEWS["RegisterExplanationReport"] = page_operation(replay_registration)
