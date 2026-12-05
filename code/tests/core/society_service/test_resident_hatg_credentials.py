"""
:module: lineage.hatg
"""
from __future__ import annotations
from tests.support.resident_hatg_credentials_test_support import LINEAGE_ID, RESIDENT_ID
from pathlib import Path

import pytest

from management_portal.identity import agent_token_auth
from management_portal.society_service.resident import hatg_credentials as resident_hatg_credentials


def _seed(config):
    store = agent_token_auth.get_agent_token_store()
    for agent_id, record in config.items():
        store.put(agent_id, record)






@pytest.fixture()
def credential_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    token_root = tmp_path / "resident_hatg"
    monkeypatch.setattr(
        resident_hatg_credentials,
        "TOKEN_ROOT",
        token_root,
    )
    return token_root


def test_portal_provisions_a_stable_resident_hatg_bearer(
    credential_store: Path,
) -> None:
    """Portal 为 Resident 签发的 HATG bearer 文件权限为 600，重复调用返回同一 token"""
    first = resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID)
    assert first is not None
    first_token = first.read_text(encoding="utf-8").strip()
    assert first_token
    assert first.stat().st_mode & 0o777 == 0o600
    auth = agent_token_auth.authenticate_bearer_token(first_token)
    assert auth is not None
    assert auth["agent_id"] == RESIDENT_ID

    second = resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID)
    assert second == first
    assert second.read_text(encoding="utf-8").strip() == first_token


@pytest.mark.parametrize("change", ["disable", "rotate", "missing_file"])
def test_existing_credential_is_never_reissued(
    credential_store: Path, change: str,
) -> None:
    """已有凭据被停用、轮换或文件丢失时 Portal 不重新签发

    :design: decision_fb910c43ab07"""
    path = resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID)
    token = path.read_text(encoding="utf-8").strip()
    store = agent_token_auth.get_agent_token_store()
    record = store.get(RESIDENT_ID)
    if change == "disable":
        record["enabled"] = False
    elif change == "rotate":
        replacement = agent_token_auth.generate_token()
        record.update(token_hash=agent_token_auth.hash_token(replacement), token_lookup=agent_token_auth.token_lookup(replacement))
    else:
        path.unlink()
    store.put(RESIDENT_ID, record)
    assert resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID) is None
    assert store.get(RESIDENT_ID) == record
    if change != "missing_file":
        assert path.read_text(encoding="utf-8").strip() == token
        assert agent_token_auth.authenticate_bearer_token(token) is None
    if change == "rotate":
        assert agent_token_auth.authenticate_bearer_token(replacement)["agent_id"] == RESIDENT_ID


def test_portal_does_not_rotate_a_manually_managed_agent_token(
    credential_store: Path,
) -> None:
    """手工管理的 agent token 不被 Portal 轮换或接管"""
    manual_token = agent_token_auth.generate_token()
    _seed({
        RESIDENT_ID: {
            "token_hash": agent_token_auth.hash_token(manual_token),
            "enabled": True,
        }
    })
    result = resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID)
    assert result is None
    stored = agent_token_auth.get_agent_token_store().list()
    assert stored[RESIDENT_ID].get("managed_by") is None
    assert agent_token_auth.verify_token_hash(stored[RESIDENT_ID]["token_hash"], manual_token)


def test_deleted_resident_bearer_stops_authenticating(
    credential_store: Path,
) -> None:
    """撤销后 Resident 的 bearer 不再通过认证、token 文件被删除，重复撤销无变化"""
    path = resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID)
    token = path.read_text(encoding="utf-8").strip()
    assert agent_token_auth.authenticate_bearer_token(token) is not None

    assert resident_hatg_credentials.revoke_resident_credential(RESIDENT_ID) is True
    assert agent_token_auth.authenticate_bearer_token(token) is None
    assert not path.exists()
    record = agent_token_auth.get_agent_token_store().get(RESIDENT_ID)
    assert record is None
    # Revoking again changes nothing; malformed IDs are ignored.
    assert resident_hatg_credentials.revoke_resident_credential(RESIDENT_ID) is False
    assert resident_hatg_credentials.revoke_resident_credential("not-a-resident") is False


@pytest.mark.parametrize("rollback", [False, True])
def test_deletion_owns_credential_cleanup(credential_store, monkeypatch, rollback):
    from management_common.state import deletions
    from management_portal.permission_system.state_declaration import cleanup_resident_tokens

    store = agent_token_auth.get_agent_token_store()
    path = resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID)
    token = path.read_text().strip()
    objects = [{"kind": "resident", "resource_id": RESIDENT_ID}]
    cause = "remove-test-resident"
    with store.database.transaction() as conn:
        with conn.raw.transaction(force_rollback=rollback):
            deletions.record(conn, "resident", RESIDENT_ID, cause=cause, deleted_by="sample_admin")
    # Even a stale callback naming this Resident must preserve a different operation.
    resident_hatg_credentials.cleanup_credential_files(objects, cause + "-stale")
    assert path.exists()
    if rollback:
        resident_hatg_credentials.cleanup_credential_files(objects, cause)
        assert path.exists()
        assert agent_token_auth.authenticate_bearer_token(token)
        return
    cleanup_resident_tokens(objects, cause)
    assert agent_token_auth.authenticate_bearer_token(token) is None
    assert resident_hatg_credentials.ensure_resident_credential(RESIDENT_ID, LINEAGE_ID) is None

    original = Path.unlink
    def unavailable(target, *args, **kwargs):
        if target == path:
            raise PermissionError("credential file busy")
        return original(target, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unavailable)
        with pytest.raises(PermissionError, match="credential file busy"):
            resident_hatg_credentials.cleanup_credential_files(objects, cause)
    assert path.exists()
    for _ in range(2):
        resident_hatg_credentials.cleanup_credential_files(objects, cause)
    assert not path.exists()
    assert store.get(RESIDENT_ID) is None
