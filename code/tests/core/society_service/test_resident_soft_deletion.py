"""Deletion replay confirms durable effects without changing retained identity.

:design: decision_d19b9909a674, decision_0f57656a2acd


:module: resident.identity
"""
from types import SimpleNamespace

import pytest

from management_portal.society_service.resident import access as resident_access, catalog as resident_catalog, workspace_domain as resident_workspace_domain


@pytest.fixture
def deleted_identity(monkeypatch):
    record = {
        "resident_id": "resident_0123456789ab",
        "lineage_id": "lineage_0123456789ab",
        "owned_workspace_id": "workspace_0123456789ab",
        "deleted_at": "2026-10-08T00:00:00Z",
        "deleted_by": "original-owner",
    }
    monkeypatch.setattr(resident_catalog, "get_catalog", lambda: SimpleNamespace(
        state_store=SimpleNamespace(resident_deletion=lambda resident_id: dict(record)),
    ))
    monkeypatch.setattr(resident_access, "can_manage", lambda record, actor: actor == "allowed")
    monkeypatch.setattr(resident_access, "is_active_actor", lambda actor: actor == "allowed")
    return record


def test_repeat_delete_keeps_first_facts_and_does_not_allocate_cleanup(deleted_identity, monkeypatch):
    """重复删除 Resident 保留首次删除的时间和操作者，并沿用首次清理计划

    :design-point:"""
    record = deleted_identity

    def unexpected(*args, **kwargs):
        pytest.fail("A deletion replay must not prepare another cleanup plan")

    monkeypatch.setattr(resident_workspace_domain, "_prepare_resident_deletion", unexpected)
    repeated = resident_workspace_domain.retry_deleted_resident(record["resident_id"], "allowed")
    assert repeated["deleted_at"] == record["deleted_at"]
    assert repeated["deleted_by"] == record["deleted_by"]


def test_repeat_delete_rechecks_permission_before_publication(deleted_identity):
    """重复删除前重新检查权限，无权调用者不触发删除投影确认

    :design-point:"""
    record = deleted_identity
    with pytest.raises(PermissionError):
        resident_workspace_domain.retry_deleted_resident(record["resident_id"], "intruder")


def test_delete_replay_preserves_unknown_historical_timestamp(deleted_identity):
    record = deleted_identity
    record["deleted_at"] = None
    replay = resident_workspace_domain.retry_deleted_resident(record["resident_id"], "allowed")
    assert replay["deleted_at"] is None
    assert replay["deleted_by"] == record["deleted_by"]
