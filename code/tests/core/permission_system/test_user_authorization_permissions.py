"""Current-input grants are atomic, bounded and share issuance receipts with question cards.

:module: security.identity-access
:importance: P1
:design: decision_b820faf42218, decision_22227d0ad075
"""
import pytest

from management_portal import permission_system
from management_portal.permission_system import temporary
from tests.support.permission_test_support import permissions, Fact  # noqa: F401

RESIDENT = "resident_abcdef123456"
SENDER_RESIDENT = "resident_123456abcdef"
MESSAGE = "msg_user_authorization"
RESOURCES = ["decision_000000000001", "decision_000000000002"]


@pytest.fixture
def grants(permissions):
    permissions.users("lender", category="intern")
    permissions.place(
        Fact("project", "AuthorizationFixture"),
        Fact("resident", RESIDENT),
        Fact("resident", SENDER_RESIDENT),
        *(Fact("decision", r, {"project": "AuthorizationFixture"}) for r in RESOURCES),
    )
    for resource in RESOURCES:
        permissions.grant("lender", resource)
        permissions.grant(SENDER_RESIDENT, resource)
    return permissions


def request_perm(grants, resources=RESOURCES, **changes):
    args = dict(
        issuer="lender",
        resident_id=RESIDENT,
        message_id=MESSAGE,
        bound_input_message_id=MESSAGE,
        execution_id="execution_current",
        source_resident_id=RESIDENT,
        credentials=[{"a": "@write", "resource_id": r} for r in resources],
        source_digest="original-source-digest",
    )
    args.update(changes)
    with grants.store.transaction() as connection:
        return permission_system.request_permission(connection, **args)


def test_receipt_reports_only_effective_denials_and_rechecks_on_replay(grants):
    deny = grants.deny(RESIDENT, RESOURCES[0], "@actions")
    first = request_perm(grants)
    assert first["blocked_by_deny"] == [
        {"a": "@write", "resource_id": RESOURCES[0], "deny_entry_id": deny.entry_id}
    ]
    assert not grants.holds(RESIDENT, "@write", RESOURCES[0])
    assert grants.holds(RESIDENT, "@write", RESOURCES[1])
    with grants.store.transaction() as connection:
        grants.store.delete(connection, where="entry_id=%s", parameters=(deny.entry_id,))
    again = request_perm(grants)
    assert again["replayed"] and "blocked_by_deny" not in again
    assert grants.holds(RESIDENT, "@write", RESOURCES[0])


def test_lineage_member_uses_the_same_belongs_permission_for_delegation(grants):
    lineage = "lineage_abcdef123456"
    grants.place(Fact("lineage", lineage, {"project": "AuthorizationFixture"}),
                 Fact("resident", SENDER_RESIDENT, {"lineage": lineage}))
    assert grants.holds(SENDER_RESIDENT, "@full", lineage)
    assert not grants.holds(RESIDENT, "@write", lineage)
    request_perm(grants, [lineage], issuer=SENDER_RESIDENT)
    assert grants.holds(RESIDENT, "@write", lineage)
    assert not grants.holds(RESIDENT, "@full", lineage)
    grants.deny(SENDER_RESIDENT, lineage, "@actions")
    assert not grants.holds(SENDER_RESIDENT, "@full", lineage)
    with pytest.raises(PermissionError):
        request_perm(grants, [lineage], issuer=SENDER_RESIDENT, message_id="msg_changed", bound_input_message_id="msg_changed")


def test_requested_grants_are_immediate_and_replay_does_not_renew(grants):
    assert not grants.holds(RESIDENT, "@write", RESOURCES[0])
    first = request_perm(grants, RESOURCES[:1])
    assert grants.holds(RESIDENT, "@write", RESOURCES[0])
    again = request_perm(grants, RESOURCES[:1])
    assert again == {**first, "replayed": True}
    expanded = request_perm(grants)
    assert expanded["authorization_id"] == first["authorization_id"]
    assert expanded["credentials"][0] == first["credentials"][0]
    assert all(c["issued_by"] == "lender" and c["message_id"] == MESSAGE for c in expanded["credentials"])
    with grants.store.read() as connection:
        receipts = grants.store.user_authorizations(connection, RESIDENT, MESSAGE)
    assert len(receipts) == 2
    assert all(r["evidence"] is None and r["source_digest"] == "original-source-digest" for r in receipts)


def test_ama_sender_is_checked_as_owner(grants, monkeypatch):
    from management_portal.permission_system import personal_ama

    monkeypatch.setattr(personal_ama, "readonly_owners_of", lambda _: {SENDER_RESIDENT: "lender"})
    grants.deny(SENDER_RESIDENT, RESOURCES[0], "@actions")
    result = request_perm(grants, RESOURCES[:1], issuer=SENDER_RESIDENT)
    assert result["credentials"][0]["issued_by"] == SENDER_RESIDENT
    assert grants.holds(RESIDENT, "@write", RESOURCES[0])


def test_resident_sender_issues_and_records_resident_issuer(grants):
    assert not grants.holds(RESIDENT, "@write", RESOURCES[0])
    result = request_perm(grants, RESOURCES[:1], issuer=SENDER_RESIDENT)
    assert grants.holds(RESIDENT, "@write", RESOURCES[0])
    assert result["credentials"][0]["issued_by"] == SENDER_RESIDENT
    with grants.store.read() as connection:
        receipts = grants.store.user_authorizations(connection, RESIDENT, MESSAGE)
    assert len(receipts) == 1
    assert receipts[0]["issuer"] == SENDER_RESIDENT
    assert receipts[0]["evidence"] is None


def test_historical_receipt_with_evidence_is_preserved_on_replay(grants):
    first = request_perm(grants, RESOURCES[:1])
    with grants.store.transaction() as connection:
        grants.store.execute(
            connection,
            "UPDATE {s}.user_authorizations SET evidence=%s WHERE message_id=%s",
            ("历史授权原文", MESSAGE),
        )
    replay = request_perm(grants, RESOURCES[:1])
    assert replay == {**first, "replayed": True}
    with grants.store.read() as connection:
        receipts = grants.store.user_authorizations(connection, RESIDENT, MESSAGE)
    assert receipts[0]["evidence"] == "历史授权原文"


@pytest.mark.parametrize("end", ["revoke", "disabled", "expiry", "completion", "regenerate"])
def test_replay_cannot_resurrect_or_expand_ended_authorization(grants, end):
    first = request_perm(grants, RESOURCES[:1])
    credential = first["credentials"][0]["credential_id"]
    store = grants.store
    with store.transaction() as connection:
        if end == "completion":
            permission_system.end_task_credentials(connection, RESIDENT, MESSAGE)
        elif end == "revoke" or end == "regenerate":
            store.delete(connection, where="entry_id=%s", parameters=(credential,))
        elif end == "disabled":
            store.execute(connection, "UPDATE {s}.scheme_entries SET disabled=TRUE WHERE entry_id=%s", (credential,))
        else:
            store.execute(
                connection,
                "UPDATE {s}.scheme_entries SET expires_at=now()-interval '1 second' WHERE entry_id=%s",
                (credential,),
            )
    with pytest.raises(temporary.LoanRefused, match="已失效"):
        request_perm(grants)
    with store.read() as connection:
        assert len(store.user_authorizations(connection, RESIDENT, MESSAGE)) == 1


def test_source_changes_and_scheme_changes_refuse_replay(grants):
    request_perm(grants)
    with pytest.raises(temporary.LoanRefused, match="来源或权限方案"):
        request_perm(grants, source_digest="modified-message")
    with grants.store.transaction() as connection:
        grants.store.execute(
            connection,
            "UPDATE {s}.user_authorizations SET scheme_id='different' WHERE message_id=%s",
            (MESSAGE,),
        )
    with pytest.raises(temporary.LoanRefused, match="来源或权限方案"):
        request_perm(grants)


def test_unheld_right_rolls_back_entire_credential_batch_and_receipt(grants):
    grants.deny("lender", RESOURCES[1], "@write")
    with pytest.raises(temporary.LoanRefused, match=f"lender.*{RESOURCES[1]}.*@write"):
        request_perm(grants)
    with grants.store.read() as connection:
        assert grants.store.user_authorizations(connection, RESIDENT, MESSAGE) == []
        assert grants.store.entries(connection, where="message_id=%s", parameters=(MESSAGE,)) == []


@pytest.mark.parametrize("requests", [
    [],
    [{"a": "@read", "resource_id": RESOURCES[0], "issuer": "forged"}],
    [{"a": "@read", "resource_id": RESOURCES[0]}] * 2,
])
def test_invalid_batches_never_issue(grants, requests):
    with pytest.raises(ValueError):
        request_perm(grants, credentials=requests)
    with grants.store.read() as connection:
        assert grants.store.user_authorizations(connection, RESIDENT, MESSAGE) == []


def test_explicit_duration_survives_task_but_cannot_be_changed_by_replay(grants):
    result = request_perm(grants, expires_in_seconds=120)
    assert all("message_id" not in c and c["expires_at"] - c["issued_at"] == 120 for c in result["credentials"])
    with grants.store.transaction() as connection:
        permission_system.end_task_credentials(connection, RESIDENT, MESSAGE)
    assert all(grants.holds(RESIDENT, "@write", r) for r in RESOURCES)
    with pytest.raises(temporary.LoanRefused):
        request_perm(grants, expires_in_seconds=240)


def test_task_deadline_is_enforced_even_without_terminal_cleanup(grants):
    receipt = request_perm(grants, RESOURCES[:1])["credentials"][0]
    with grants.store.read() as connection:
        loan, = grants.store.entries(connection, where="entry_id=%s", parameters=(receipt["credential_id"],))
    assert receipt["expires_at"] is None
    assert loan.expires_at == receipt["deadline_at"]
    assert loan.live(receipt["deadline_at"] - 0.001)
    assert not loan.live(receipt["deadline_at"])


def test_credential_schema_explains_task_and_duration_receipts():
    from management_portal.hatg.catalog import declaration, instruction_catalog

    assert "AcceptUserAuthorization" not in instruction_catalog()
    create = {field.name: field for field in declaration("CreateTemporaryCredential").result}
    assert create["expires_at"].type == "any"
    assert "null" in create["expires_at"].description
    assert create["deadline_at"].type == "number"
    assert set(create["lifetime"].enum) == {"task", "duration"}
    req = declaration("RequestPermission")
    assert set(req.parameter_map) == {"credentials", "expires_in_seconds", "message_id"}
    assert req.parameter_map["credentials"].required
    assert not req.parameter_map["expires_in_seconds"].required
    assert not req.parameter_map["message_id"].required
    field = next(f for f in req.result if f.name == "credentials")
    assert all(word in field.description for word in ("deadline_at", "null", "完成", "失败", "取消"))
    # The credential list is read through GetEffectivePermissions.temporary.
    listed = next(f for f in declaration("GetEffectivePermissions").result if f.name == "temporary")
    assert all(word in listed.description for word in ("deadline_at", "expires_at"))
    assert "instruction.not_found" in declaration("RevokeTemporaryCredential").description


def test_consumed_source_is_bound_to_primary_task_and_cannot_cross_tasks(grants):
    result = request_perm(grants, bound_input_message_id="msg_primary")
    assert all(c["message_id"] == "msg_primary" for c in result["credentials"])
    with pytest.raises(temporary.LoanRefused):
        request_perm(grants, bound_input_message_id="msg_next", execution_id="execution_next")
    with grants.store.transaction() as connection:
        permission_system.end_task_credentials(connection, RESIDENT, "msg_primary")
    assert all(not grants.holds(RESIDENT, "@write", r) for r in RESOURCES)


def test_disabled_user_cannot_issue(grants):
    from management_portal.permission_system.categories import accounts

    accounts().upsert_user("lender", actor="portal", status="disabled")
    with pytest.raises(PermissionError, match="停用"):
        request_perm(grants)


def test_question_card_approval_shares_receipt_and_prevents_resurrection_via_request_permission(grants):
    from management_portal.permission_system import temporary as temp

    _scheme, engine, _instance = permission_system.active().current()
    staged = temp.issue_prepared(
        engine, _scheme, issuer="lender", recipient=RESIDENT, a="@write", resource=RESOURCES[0],
        message_id=MESSAGE, input_prepared=lambda r, m, i, connection: (r, m, i) == (RESIDENT, MESSAGE, "lender"),
    )
    with grants.store.transaction() as connection:
        activated = permission_system.activate_approved_task_credentials(
            connection, issuer="lender", resident_id=RESIDENT, message_id=MESSAGE,
            credentials=[{"a": "@write", "resource_id": RESOURCES[0]}],
            source_resident_id=RESIDENT, source_digest="original-source-digest",
        )
    assert activated == 1
    with grants.store.read() as connection:
        receipts = grants.store.user_authorizations(connection, RESIDENT, MESSAGE)
    assert len(receipts) == 1
    assert receipts[0]["credential_id"] == staged["credential_id"]
    assert receipts[0]["evidence"] is None
    assert receipts[0]["issuer"] == "lender"

    # Re-requesting the same permission during execution replays the card grant.
    replayed = request_perm(grants, RESOURCES[:1])
    assert replayed["replayed"] is True
    assert replayed["authorization_id"] == receipts[0]["authorization_id"]
    assert replayed["credentials"][0]["credential_id"] == staged["credential_id"]

    # Revoking the card grant prevents RequestPermission from resurrecting it.
    temp.revoke(grants.store, staged["credential_id"], actor="lender")
    with pytest.raises(temp.LoanRefused, match="已失效"):
        request_perm(grants, RESOURCES[:1])


def test_failed_audit_rolls_back_credentials(grants, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("audit write failed")

    monkeypatch.setattr(type(grants.store), "record_user_authorization", fail)
    with pytest.raises(RuntimeError, match="audit write"):
        request_perm(grants)
    with grants.store.read() as connection:
        assert grants.store.entries(connection, where="message_id=%s", parameters=(MESSAGE,)) == []


def test_issuer_permission_change_cannot_commit_between_check_and_signature(grants, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    checked, release, changed = Event(), Event(), Event()
    store_cls = type(grants.store)
    original = store_cls.add

    def gated(self, connection, entries):
        if any(e.message_id == MESSAGE for e in entries):
            checked.set()
            assert release.wait(5)
        return original(self, connection, entries)

    monkeypatch.setattr(store_cls, "add", gated)

    def remove_right():
        with grants.store.transaction() as connection:
            grants.store.execute(
                connection,
                "DELETE FROM {s}.scheme_entries WHERE scheme_id=%s AND p_node='lender' AND expires_at IS NULL",
                (grants.store.scheme_id,),
            )
            changed.set()
            grants.store.bump(connection)

    with ThreadPoolExecutor(max_workers=2) as pool:
        issuance = pool.submit(request_perm, grants, RESOURCES[:1])
        try:
            assert checked.wait(5)
            removal = pool.submit(remove_right)
            assert changed.wait(5)
            assert not removal.done()
        finally:
            release.set()
        result = issuance.result(timeout=5)
        removal.result(timeout=5)
    # Issuance linearized first; later issuer loss follows existing loan semantics.
    assert result["credentials"]
    with pytest.raises(temporary.LoanRefused):
        request_perm(grants, RESOURCES[1:])


def test_deleted_recipient_refuses_replay_and_fresh_credentials(grants):
    from management_common.state import deletions

    request_perm(grants, RESOURCES[:1])
    with grants.store.transaction() as connection:
        deletions.record(connection, "resident", RESIDENT, cause="drop-recipient", deleted_by="owner")
    for message in (MESSAGE, "later-message"):
        with pytest.raises(temporary.LoanRefused, match="已删除"):
            request_perm(grants, message_id=message)
    with grants.store.read() as connection:
        assert len(grants.store.user_authorizations(connection, RESIDENT, MESSAGE)) == 1
        assert not grants.store.user_authorizations(connection, RESIDENT, "later-message")
