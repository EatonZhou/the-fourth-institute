"""Shared test fixtures for family quota."""

from __future__ import annotations
from tests.support.family_test_support import set_role
from types import SimpleNamespace
import pytest
from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.lineage import resident_nodes as lineage_resident_nodes; from management_portal.society_service.resident import backend as resident_backend, domain as resident_domain, intake_domain as resident_intake_domain, record_domain as resident_record_domain
from management_portal.society_service.domain_ports import execution_port
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.resident_mailbox_requeue_test_support import _record
from management_portal.society_service.resident import input_queue_domain as resident_input_queue_domain


def _account(route, weekly, *, short=90, provider="codex", fresh=True, duration=False, kind="subscription_login"):
    return {"account_id": f"{provider}_{route}", "provider": provider, "backend_route_id": route, "kind": kind, "login_state": "logged_in",
            "selection_catalog": {"fresh": True, "default_model": "default", "models": ["default"]},
            "quota_reserve": {"status": "available", "fresh": fresh, "remaining": min(weekly, short),
                              "windows": [{"window": "primary" if duration else "seven_day",
                                           "window_duration_mins": 10080 if duration else None,
                                           "remaining_percent": weekly, "resets_at": 123456},
                                          {"window": "five_hour", "remaining_percent": short}]}}


@pytest.fixture
def quota_family(team, monkeypatch):
    monkeypatch.setattr(resident_intake_domain, "resolve_context_refs", lambda *args, **kwargs: {})
    facade_id = team.source["resident_id"]
    member_id = team.target["resident_id"]
    steward = lineage_resident_nodes.create_lineage_resident(team.lineage_id, {
        "title": "Quota steward", "backend": "codex", "mode": "new_session",
    }, ACTOR)["resident"]
    steward_id = steward["resident_id"]
    # A second Resident the steward can arrange a request to, made before the Family exists.
    spare_id = lineage_resident_nodes.create_lineage_resident(team.lineage_id, {
        "title": "数据库迁移", "backend": "codex", "mode": "new_session",
    }, ACTOR)["resident"]["resident_id"]
    resident_input_queue_domain.commit_resident_intake_state(_record(steward_id), "closed")
    set_role(facade_id, family_id="fbi_test", actor=ACTOR)
    set_role(steward_id, role="steward", family_id="fbi_test", actor=ACTOR)
    from tests.support.isa_test_support import ok
    ok("UpdateFacadeMembers", {"resident_id": facade_id, "member_ids": [member_id, steward_id]}, actor=ACTOR)
    resident_input_queue_domain.commit_resident_intake_state(_record(facade_id), "open")
    monkeypatch.setattr(family_facade, "family_steward_id", lambda _: steward_id)
    monkeypatch.setattr(family_facade, "family_member_ids", lambda _: {member_id})
    monkeypatch.setattr(resident_backend, "session_record", lambda _: {})
    for rid, route in ((member_id, "one"), (steward_id, "one"), (spare_id, "two")):
        record = _record(rid); record["backend_route_id"] = route
        resident_record_domain.save_resident_record(record, commit_configuration=True)
    accounts = [_account("one", 4), _account("two", 90)]
    monkeypatch.setattr(execution_port, "service", lambda: SimpleNamespace(accounts=lambda: {"accounts": accounts}))
    message_id = "msg_1234567890abcdef"
    resident_domain.deliver_resident_message_content(facade_id, ACTOR, "持续检查权限并修复所有缺陷", message_id=message_id)
    return SimpleNamespace(facade=facade_id, member=member_id, steward=steward_id, spare=spare_id,
                           message=message_id, accounts=accounts)
