"""Shared test fixtures for family work summaries."""

from types import SimpleNamespace
import pytest
from tests.support.resident_context_test_support import context, A, B, C, _record
from management_portal.society_service.resident_context import work_summary as work
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import conversation_stream as resident_conversation_stream, held_infos as resident_held_infos, intake_domain as resident_intake_domain


SUMMARY = {"current_focus": "维护登录", "active_threads": ["权限分工"], "durable_expertise": ["登录"],
           "recent_results": ["修正权限边界"], "primary_ownership": ["登录"], "supporting_expertise": [],
           "branch_delta": "", "route_when": ["登录请求"], "avoid_when": ["页面样式"]}


@pytest.fixture
def setup_work(context, monkeypatch):
    context.source.records.append(_record(C, "门面"))
    context.sync_catalog()
    roles = {"member": [A, B], "steward": ["resident_dddddddddddd"], "router": ["resident_eeeeeeeeeeee"], "facade": [C]}
    records = {rid: {"resident_id": rid, "title": rid, "family": {"family_id": "function_block_aaaaaaaaaaaa", "role": role}}
               for role, ids in roles.items() for rid in ids}
    monkeypatch.setattr(work, "resident_context", lambda: context)
    monkeypatch.setattr(work, "_record", lambda rid: records[rid])
    monkeypatch.setattr(work, "_records", lambda ids: {rid: records[rid] for rid in ids if rid in records})
    monkeypatch.setattr(work, "_visible", lambda actor, rid: records[rid])
    monkeypatch.setattr(work, "_family", lambda record: ({"title": "登录组", "goal": "维护登录"}, roles))
    monkeypatch.setattr(family_facade, "is_facade", lambda record: record["resident_id"] in roles["facade"])
    monkeypatch.setattr(family_facade, "relay_target_ids", lambda record: roles["member"] + roles["steward"]
                        if record["resident_id"] == C else [])
    # These Families' facades kept no notices (their relay state lives in no Lineage here).
    monkeypatch.setattr(family_facade, "kept_notices", lambda facade: [])
    states ={"one": "completed", "two": "completed", "running": "running", "failed": "failed"}
    completed_at = {"one": "2026-11-26T10:01:00Z", "two": "2026-11-26T10:00:00Z"}
    refs = {}
    pending, sent = [], []
    repo = SimpleNamespace(messages=SimpleNamespace(stored_messages_many=lambda requests: {
                               (rid, mid): {'business_ref': refs[mid]} for rid, mid in requests if mid in refs}),
                           input_state=lambda rid, mid: {"state": states[mid]} if mid in states else None,
                           input_statuses_by_id=lambda requests: {
                               (rid, mid): {"state": states[mid], "updated_at": completed_at.get(mid, "")}
                               for rid, mid in requests if mid in states
                           },
                           message_business_ref=lambda rid, mid: refs.get(mid, ""))
    monkeypatch.setattr(resident_conversation_stream, "get_repository", lambda: repo)
    monkeypatch.setattr(resident_held_infos, "peek", lambda record: list(pending))
    monkeypatch.setattr(resident_held_infos, "peek_many", lambda batch: {
        record['resident_id']: list(pending) for record in batch})
    monkeypatch.setattr(resident_held_infos, "is_info", lambda record, mid: mid == "info")
    def deliver(rid, actor, text, **kwargs):
        from management_portal.society_service.resident.message_contract import message_identity
        message_identity(kwargs["message_id"])
        sent.append((rid, actor, text, kwargs))
        pending.append({"message_id": kwargs["message_id"]})
        refs[kwargs["message_id"]] = kwargs["business_ref"]
    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", deliver)
    return context, roles, records, states, refs, pending, sent
