"""Program recovery stops retrying work that a deleted Resident can never finish.

:module: resident.identity
"""
from tests.support.lineage_program_runtime_claims_test_support import lineage_id
from types import SimpleNamespace

from management_common.principal.principal_core import OperationIdentity
from management_portal.society_service.lineage import recovery_policy as lineage_recovery_policy; from management_portal.society_service.resident import catalog as resident_catalog; from management_portal.society_service.graph import paths as trigger_paths
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream

LINEAGE = "lineage_aaaaaaaaaaaa"
GONE = "resident_aaaaaaaaaaaa"
LIVE = "resident_bbbbbbbbbbbb"


def catalog(monkeypatch, records):
    def get(resident_id, *, include_deleted=False):
        if resident_id not in records:
            raise KeyError(resident_id)
        return records[resident_id]
    monkeypatch.setattr(resident_catalog, "get_catalog", lambda: SimpleNamespace(get=get))


def event(actor):
    return {"id": "event", "type": "manual.triggered", "payload": {}, "occurred_at": "2026-10-17T00:00:00Z",
            "identity": OperationIdentity.for_actor(actor).to_dict()}


def test_an_event_of_a_deleted_resident_needs_an_explicit_reissue(monkeypatch):
    """已删除 Resident 发起的待恢复 Event 判为永久失败，在世或未登记的身份照常恢复"""
    catalog(monkeypatch, {GONE: {"resident_id": GONE, "deleted_at": "2026-09-29T01:03:30Z"},
                          LIVE: {"resident_id": LIVE, "deleted_at": ""}})
    assert "deleted Resident" in lineage_recovery_policy.permanent_error(event(GONE))
    assert lineage_recovery_policy.permanent_error(event(LIVE)) == ""
    assert lineage_recovery_policy.permanent_error(event("resident_cccccccccccc")) == ""
    assert lineage_recovery_policy.permanent_error(event("sample_admin")) == ""


def test_deletion_closes_accepted_handoff(lineage_id):
    from tests.support.canonical_domain_fixture import canonical_projection

    canonical_projection(GONE, lineage_id=lineage_id)
    receipt = resident_conversation_stream.get_repository()
    receipt.set_input_state(GONE, "msg_gone", "queued")
    source = event(LIVE)
    path = trigger_paths.begin_event(lineage_id, "source", source, cause_kind="external", cause_id=LIVE)
    trigger_paths.admit_resident(lineage_id, resident_id=GONE, message_id="msg_gone",
                                 source_wire_id="wire", trigger_path_id=path, event=source)
    trigger_paths.event_settled(path, "source", source["id"])
    assert resident_catalog.close_mailbox(GONE, "2026-12-03T00:00:00Z") == ["msg_gone"]
    assert trigger_paths.get(lineage_id, path)["status"] == "cancelled"
