"""User actions on fixed report revisions and their evidence."""
from . import review
from .persistent_media import PersistentMedia
from .report import build_report, isa_reader, reauthorize
from .store import ReportStore


_SOURCE_READS = {
    "GetMessage", "GetInputState", "GetLineage", "GetSharedState", "GetProject",
    "GetResearchMap", "ResolveResource",
}


def validate_sources(actor, *, report_id=None, revision=None, sources=None):
    if report_id:
        store = ReportStore()
        record, _, snapshot = store.get(report_id, actor, revision)
        changed = False
        if snapshot.get("content_kind") != "explanation":
            fresh = build_report(snapshot["target"], actor=actor, read=store.read)
            changed = fresh["version"] != snapshot.get("source_version", snapshot["version"])
        return {"readable": True, "source_changed": changed, "latest_revision": record["revision"]}

    if not isinstance(sources, list) or len(sources) > 400:
        raise ValueError("无效的报告来源")
    for source in sources:
        read = source.get("read") if isinstance(source, dict) else None
        if not isinstance(read, dict) or read.get("instruction") not in _SOURCE_READS:
            raise ValueError("无效的报告来源")
    reauthorize({"sources": sources}, actor=actor)
    return {"readable": True}


def _review_updated_revision(store, result, actor):
    if result.get("quality") == "high":
        result["review"] = review.submit(store, result["report_id"], result["revision"], actor)
    return result


def refresh(report_id, actor, changes):
    receipt = isa_reader(actor)("UpdateResource", {"resource_id": report_id, "changes": changes})
    resource = receipt.get("resource") or receipt
    store = ReportStore()
    result = store.response(report_id, actor, resource.get("revision"))
    return _review_updated_revision(store, result, actor)


def attach(report_id, actor, expected_revision, address):
    store = ReportStore()
    result = store.attach(report_id, actor, expected_revision, address)
    return _review_updated_revision(store, result, actor)


def submit_review(report_id, revision, actor, *, video=False):
    store = ReportStore()
    media = None
    if video:
        media = PersistentMedia(store).status(report_id, revision, actor, quality="high", include_review=False)
        if not media or media.get("status") != "ready":
            raise ValueError("请先生成固定视频")
    return review.submit(store, report_id, revision, actor, media=media)
