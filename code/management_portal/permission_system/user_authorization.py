"""Unified credential authorization for RequestPermission and question-card approval.

Both paths share the same issuer-capability check on the active transaction and
the same durable authorization receipt in ``permission.user_authorizations``.
They differ only in activation: ``RequestPermission`` creates active entries
immediately during the executing input; question-card approval activates its
pre-staged entries when the answer input is admitted.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import time
from typing import Any
from uuid import uuid4

from . import inline
from .credential_terms import MAX_SECONDS, LoanRefused, credential, party_key, valid_seconds
from .engine import Grants
from .engine.model import Entry, PERMIT
from .engine.store import Store, new_entry_id
from .scheme.compiler import CompiledScheme


def forget_resident(connection, resident_id):
    from management_common.portal.database import _database_schema

    connection.execute(f'DELETE FROM "{_database_schema("permission")}".user_authorizations '
                       'WHERE resident_id=%s', (resident_id,))


def validate_requests(credentials: Any, *, allow_empty: bool = False) -> list[tuple[str, str]]:
    if not isinstance(credentials, list):
        raise ValueError("权限列表必须为准确的 {a, resource_id} 列表")
    if not allow_empty and not 1 <= len(credentials) <= 20:
        raise ValueError("每次申请 1 至 20 项明确权限")
    if allow_empty and len(credentials) > 20:
        raise ValueError("每次最多申请 20 项明确权限")
    requests: list[tuple[str, str]] = []
    for item in credentials:
        if not isinstance(item, dict) or set(item) != {"a", "resource_id"}:
            raise ValueError("每项权限只包含 a 和 resource_id")
        if any(not isinstance(value, str) or not value.strip() or value != value.strip() for value in item.values()):
            raise ValueError("权限动作和资源必须是非空的准确标识")
        requests.append((item["a"], item["resource_id"]))
    if len(set(requests)) != len(requests):
        raise ValueError("权限列表不可重复")
    return requests


def authorize(
    store: Store,
    scheme: CompiledScheme,
    connection,
    *,
    issuer: str,
    resident_id: str,
    message_id: str,
    requests: Sequence[tuple[str, str]],
    source_resident_id: str,
    bound_input_message_id: str,
    execution_id: str,
    source_digest: str,
    expires_in_seconds: int | None,
    activate: Callable[[list[tuple[str, str]], float], list[Entry]],
    clock: Callable[[], float] | None = None,
    before_decide: Callable[[float], None] | None = None,
    verify_existing: bool = False,
    allow_invalid_a_refusal: bool = False,
) -> dict[str, Any]:
    """Check issuer rights on ``connection``, activate missing grants, and write receipts."""
    from .personal_ama import readonly_owners_of

    if resident_id == issuer:
        raise ValueError("不能给自己签发临时凭证")
    if party_key(resident_id) == party_key(issuer):
        raise ValueError("个人 AMA 的 Resident 与其主人是同一身份，主人的权限它已经拥有，不能在两者之间签发临时凭证")

    from management_common.state import deletions
    deletions.lock_identity(connection, resident_id)
    if deletions.get(connection, "resident", resident_id):
        raise LoanRefused("已删除的 Resident 不能获得授权")
    previous = store.user_authorizations(connection, resident_id, message_id)
    if any(
        row["issuer"] != issuer
        or (row["source_digest"] and row["source_digest"] != source_digest)
        or row["scheme_id"] != store.scheme_id
        or (row["execution_id"] and row["execution_id"] != execution_id)
        or row["source_resident_id"] != source_resident_id
        or row["bound_input_message_id"] != bound_input_message_id
        or row["lifetime_seconds"] != expires_in_seconds
        for row in previous
    ):
        raise LoanRefused("原授权的来源或权限方案已变化，不能重新签发")

    loans = {
        loan.entry_id: loan
        for loan in store.entries(
            connection,
            where="entry_id=ANY(%s)",
            parameters=([row["credential_id"] for row in previous],),
        )
    } if previous else {}
    recorded = {(row["a_node"], row["r_node"]): row for row in previous}
    to_authorize = [(a, resource) for a, resource in requests if (a, resource) not in recorded]
    to_check = list(requests) if verify_existing else to_authorize

    grants: Grants | None = None
    resource_paths: dict[str, list[str]] = {}
    if to_check:
        subject = readonly_owners_of([issuer]).get(issuer) or issuer
        path = store.paths("P", [subject], connection).get(subject) or scheme.trees["P"].element_path(subject)
        grants = Grants(store.entries_for(path, recipient=issuer, connection=connection))
        resource_paths = store.paths(
            "R",
            [resource for _a, resource in to_check if resource not in scheme.trees["R"].nodes],
            connection,
        )

    # Read decision time after all owner reads so blocking reads cannot hide an expiry.
    now = (
        float(store.execute(connection, "SELECT extract(epoch FROM clock_timestamp()) AS now").fetchone()["now"])
        if clock is None else float(clock())
    )
    if before_decide is not None:
        before_decide(now)

    # Receipts survive revocation, expiry, task completion and regeneration.
    # Even a later superset must not recreate an earlier revoked grant.
    expected_message_id = bound_input_message_id if expires_in_seconds is None else ""
    for row in previous:
        loan = loans.get(row["credential_id"])
        if (
            loan is None
            or loan.disabled
            or not loan.live(now)
            or (loan.p, loan.a, loan.r, loan.issued_by) != (resident_id, row["a_node"], row["r_node"], issuer)
            or loan.message_id != expected_message_id
        ):
            raise LoanRefused("原授权凭证已失效，不能凭同一条消息重新签发")

    if grants is not None:
        for a, resource in to_check:
            if a not in scheme.trees["A"].nodes:
                if allow_invalid_a_refusal:
                    raise LoanRefused(f"签发者 {issuer} 对 {resource} 没有 {a}，不能签发")
                raise ValueError(f"{a} 不是 A 树的节点")
            if not grants.decide(
                scheme.trees["A"].element_path(a),
                resource_paths.get(resource) or scheme.trees["R"].element_path(resource),
                now,
            ).allowed:
                raise LoanRefused(f"签发者 {issuer} 对 {resource} 没有 {a}，不能签发")

    authorization_id = previous[0]["authorization_id"] if previous else "authorization_" + uuid4().hex
    activated: list[Entry] = []
    if to_authorize:
        activated = activate(to_authorize, now)
        for entry in activated:
            store.record_user_authorization(
                connection,
                resident_id=resident_id,
                message_id=message_id,
                a=entry.a,
                resource_id=entry.r,
                authorization_id=authorization_id,
                credential_id=entry.entry_id,
                issuer=issuer,
                source_digest=source_digest,
                evidence=None,
                source_resident_id=source_resident_id,
                bound_input_message_id=bound_input_message_id,
                execution_id=execution_id,
                lifetime_seconds=expires_in_seconds,
            )
            loans[entry.entry_id] = entry
            recorded[(entry.a, entry.r)] = {"credential_id": entry.entry_id}

    result = [
        credential(loans[recorded[(a, resource)]["credential_id"]])
        for a, resource in requests
        if (a, resource) in recorded
    ]
    return {
        "authorization_id": authorization_id,
        "credentials": result,
        "replayed": not bool(activated),
        "activated_count": len(activated),
    }


def request(
    engine,
    scheme: CompiledScheme,
    connection,
    *,
    issuer: str,
    resident_id: str,
    message_id: str,
    credentials: list[dict[str, str]],
    source_digest: str,
    bound_input_message_id: str,
    execution_id: str,
    source_resident_id: str,
    expires_in_seconds: int | None = None,
) -> dict[str, Any]:
    """Issue immediate credentials for a Resident's current executing input."""
    if (
        not issuer
        or not resident_id.startswith("resident_")
        or not message_id
        or not source_digest
        or not bound_input_message_id
        or not execution_id
        or not source_resident_id
    ):
        raise ValueError("需要当前执行输入的完整来源证明")
    if expires_in_seconds is not None:
        valid_seconds(expires_in_seconds)
    requests = validate_requests(credentials, allow_empty=False)
    for a, _resource in requests:
        if a not in scheme.trees["A"].nodes:
            raise ValueError(f"{a} 不是 A 树的节点")

    store = engine.store
    with store.transaction(connection) as connection:
        inline.lock(connection, bound_input_message_id)
        lasting = MAX_SECONDS if expires_in_seconds is None else valid_seconds(expires_in_seconds)
        bound_message_id = bound_input_message_id if expires_in_seconds is None else ""

        def activate(to_authorize: list[tuple[str, str]], now: float) -> list[Entry]:
            entries = [
                Entry(
                    new_entry_id(), PERMIT, resident_id, a, resource,
                    issued_by=issuer, issued_at=now, expires_at=now + lasting,
                    message_id=bound_message_id,
                )
                for a, resource in to_authorize
            ]
            store.add(connection, entries)
            stored = {
                entry.entry_id: entry
                for entry in store.entries(
                    connection,
                    where="entry_id=ANY(%s)",
                    parameters=([entry.entry_id for entry in entries],),
                )
            }
            return [stored[entry.entry_id] for entry in entries]

        clock = None if engine.clock is time.time else engine.clock
        outcome = authorize(
            store,
            scheme,
            connection,
            issuer=issuer,
            resident_id=resident_id,
            message_id=message_id,
            requests=requests,
            source_resident_id=source_resident_id,
            bound_input_message_id=bound_input_message_id,
            execution_id=execution_id,
            source_digest=source_digest,
            expires_in_seconds=expires_in_seconds,
            activate=activate,
            clock=clock,
        )
        # A signed loan is distinct from effective access. Re-evaluate on
        # replay too, since the recipient's membership or policy may change.
        blocked = [
            {"a": action, "resource_id": resource, "deny_entry_id": decision.deny.entry_id}
            for (action, resource), decision in zip(requests, engine.decide(resident_id, requests))
            if decision.deny is not None
        ]
        return {
            "authorization_id": outcome["authorization_id"],
            "credentials": outcome["credentials"],
            "replayed": outcome["replayed"],
            **({"blocked_by_deny": blocked} if blocked else {}),
        }
