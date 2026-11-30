"""Shared test fixtures for family supervision."""

from types import SimpleNamespace
import uuid
import pytest
from management_portal.society_service.family import facade as family_facade, supervision as supervision
from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, protocol as resident_protocol, lifecycle_domain as resident_lifecycle_domain, input_queue_domain as resident_input_queue_domain
from tests.support.isa_test_support import ok
from tests.support.family_familize_test_support import lineage, charters, future_creation_store, resident


@pytest.fixture
def team(lineage, charters, monkeypatch):
    member = resident(lineage, "Worker")
    other = resident(lineage, "Replacement")
    created = ok("Familize", {"lineage_id": lineage, "resident_ids": [member, other], "title": "Recovery"})
    facade, steward = created["facade_resident_id"], created["steward_resident_id"]
    repo = resident_conversation_stream.get_repository()
    sent, alerts = [], []
    def state(rid, mid, status):
        try:
            previous = repo.input_state(rid, mid)["state"]
        except KeyError:
            previous = ""
        if previous in {"failed", "cancelled", "completed"} and previous != status:
            repo.reopen_input(rid, mid)
        repo.set_input_state(rid, mid, status)
    def message(rid=member, status="failed", ref="", *, enqueue=False):
        mid = "msg_" + uuid.uuid4().hex
        item = resident_input_queue_domain.build_message("user", "original task", "sample_admin", message_id=mid)
        if ref:
            item["business_ref"] = ref
        if enqueue:
            from management_portal.society_service.resident import domain as resident_domain
            resident_domain.deliver_resident_message_content(rid, "sample_admin", "original task", message_id=mid, business_ref=ref)
        else:
            resident_lifecycle_domain.append_conversation_message(rid, item)
        state(rid, mid, status)
        return mid
    def deliver(facade_id, steward_id, actor, text, **options):
        sent.append({"facade": facade_id, "resident_id": steward_id, "actor": actor, "text": text, **options})
        mid = options["message_id"]
        item = resident_input_queue_domain.build_message("user", text, facade_id, message_id=mid)
        item["business_ref"] = options["business_ref"]
        repo.accept_user_message(steward_id, item)
        state(steward_id, mid, "queued")
    monkeypatch.setattr(family_facade, "tell_steward", deliver)
    from management_portal.society_service.lineage import human_notifications as lineage_human_notifications
    monkeypatch.setattr(lineage_human_notifications, "create_notification", lambda lid, **kw: alerts.append(kw))
    def check(mid=None, rid=member, event_type="resident.work_failed", **kwargs):
        event = {"type": event_type, "payload": {"resident_id": rid, "message_id": mid}} if mid else {"type": "time.reached"}
        return supervision.check(lineage, created["family_id"], steward, event=event, **kwargs)
    def intake(rid, mode):
        resident_protocol.change_resident_state(rid, "sample_admin", state_domain="intake", transition=mode)
    for rid in (facade, member, other, steward):
        intake(rid, "open")
    return SimpleNamespace(lineage=lineage, family=created, facade=facade, steward=steward,
                           member=member, other=other, sent=sent, alerts=alerts,
                           state=state, message=message, check=check, intake=intake, repo=repo)
