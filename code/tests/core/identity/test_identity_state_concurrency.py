"""Identity storage consumes each password reset atomically across connections.

:module: platform.data
"""
from concurrent.futures import ThreadPoolExecutor
from management_portal.identity.portal_password_reset import PortalPasswordResetStore


def test_reset_token_can_be_consumed_by_only_one_connection():
    """多个连接并发使用同一个密码重置令牌时只有一个成功"""
    token = PortalPasswordResetStore().issue("engineer")

    def consume(index):
        try:
            return PortalPasswordResetStore().consume(token)
        except PermissionError:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(consume, range(16)))
    assert results.count("engineer") == 1


def test_authenticator_reads_are_scoped_and_follow_removal(tmp_path, monkeypatch):
    from management_portal.identity.portal_passkeys import PortalPasskeyStore
    from management_portal.identity.portal_two_factor import PortalTwoFactorStore, generate_totp_secret
    from management_portal.permission_system.access import identity_store

    keys = PortalPasskeyStore()
    factors = PortalTwoFactorStore(tmp_path / "test.key")
    for name in ("one", "two"):
        entry = keys.add(name, user_handle=keys.user_handle(name), credential_id=name.encode(),
                         public_key=b"fixture", sign_count=2, name=name, transports=["internal"],
                         device_type="single_device", backed_up=False)
    codes = factors.enable("two", generate_totp_secret())

    def no_collection(*_args, **_kwargs):
        raise AssertionError("single-user read loaded the full collection")

    with monkeypatch.context() as patch:
        patch.setattr(identity_store, "read_rows", no_collection)
        assert keys.status("two")["credentials"] == [entry]
        assert [d.id for d in keys.credential_descriptors("two")] == [b"two"]
        owner, record = keys.credential(entry["credential_id"])
        assert owner == "two" and record["sign_count"] == 2 and record["user_handle"]
        assert record["last_used_at"] == 0 and "username" not in record
        assert not factors.enabled("one")
        assert factors.status("two")["recovery_codes_remaining"] == len(codes)
    assert keys.delete_credential("two", entry["credential_id"])
    assert keys.credential(entry["credential_id"]) is None
    assert keys.status("one")["count"] == 1
    assert factors.verify("two", codes[0]) == "recovery"
    assert factors.status("two")["recovery_codes_remaining"] == len(codes) - 1
