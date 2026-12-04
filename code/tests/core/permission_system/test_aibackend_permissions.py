"""An AI backend is managed by its registrant and used by its use scope (decision_09ddd61a51e4).

Each execution account or model API has one ``aibackend`` resource.  The
default scheme places it under "每个 AI 接入", gives its registrant ``@admin``
and gives every principal in its use scope "使用 AI 接入".  The use scope is
the backend's own ``grantees``; ``EVERYONE`` reaches every User and Resident.

:module: security.identity-access
:design: decision_09ddd61a51e4
"""
import pytest

from management_portal.permission_system.facts import fact_from_record
from management_portal.permission_system.scheme.vocabulary import EVERYONE
from management_portal.resources import aibackend_store
from tests.support.permission_test_support import Fact, permissions  # noqa: F401

PUBLIC, PRIVATE = "aibackend_0123456789ab", "aibackend_ba9876543210"
RESIDENT, OTHER_RESIDENT, LINEAGE = "resident_0123456789ab", "resident_ba9876543210", "lineage_0123456789ab"


@pytest.fixture
def placed(permissions):
    permissions.users("owner", "member")
    permissions.users("root")
    permissions.administrator("root")
    permissions.place(Fact("project", "Team"), Fact("lineage", LINEAGE, {"project": "Team"}),
                      Fact("resident", RESIDENT, {"lineage": LINEAGE}), Fact("project", "Other"),
                      Fact("lineage", "lineage_ba9876543210", {"project": "Other"}),
                      Fact("resident", OTHER_RESIDENT, {"lineage": "lineage_ba9876543210"}))
    return permissions


def backend(resource_id, *grantees, registrant="owner"):
    return fact_from_record({"resource_id": resource_id, "created_by": registrant, "grantees": list(grantees)}, "aibackend")


def test_default_scheme_places_backends_and_names_who_manages_and_uses_them(permissions):
    """默认方案：AI 接入在“共享”下，登记人管理，使用范围内的主体持有“使用 AI 接入”"""
    from management_portal.permission_system.scheme.repository import builtin_documents

    document = builtin_documents()["default"]
    actions = {node["id"]: node for node in document["trees"]["A"]["nodes"]}
    resources = {node["id"]: node for node in document["trees"]["R"]["nodes"]}
    rules = {entry["id"]: entry for entry in document["entries"]}
    assert actions["@use_backend"]["parent"] == "@contributor"
    assert (resources["@backends"]["parent"], resources["@backends"]["each"]) == ("@shared", "aibackend")
    assert (rules["aibackend_registrant"]["relation"], rules["aibackend_registrant"]["a"]) == ("creator", "@admin")
    assert (rules["aibackend_grantees"]["relation"], rules["aibackend_grantees"]["a"]) == ("grantees", "@use_backend")
    # No rule opens every backend at once: a public backend is public by its own use scope.
    assert not [entry for entry in document["entries"] if entry.get("r") == "@backends" and "p" in entry]


def test_a_public_backend_is_used_by_everyone_and_managed_by_its_registrant(placed):
    """使用范围为所有人：每个 User 和 Resident 都能用；只有登记人和 Portal 管理员能管理"""
    placed.place(backend(PUBLIC, EVERYONE))
    for principal in ("owner", "member", "root", RESIDENT, OTHER_RESIDENT):
        assert placed.holds(principal, "@use_backend", PUBLIC)
    assert placed.holds("owner", "@admin", PUBLIC) and placed.holds("root", "@admin", PUBLIC)
    for principal in ("member", RESIDENT):
        assert not placed.holds(principal, "@admin", PUBLIC)


def test_a_private_backend_is_used_only_by_those_who_manage_it(placed):
    """使用范围为空：只有登记人和 Portal 管理员能用"""
    placed.place(backend(PRIVATE))
    assert placed.holds("owner", "@use_backend", PRIVATE) and placed.holds("root", "@use_backend", PRIVATE)
    for principal in ("member", RESIDENT, OTHER_RESIDENT):
        assert not placed.holds(principal, "@use_backend", PRIVATE)


def test_the_use_scope_names_users_residents_lineages_and_projects(placed):
    """使用范围可以点名 User、Resident、Lineage 或 Project；Project 覆盖其中全部 Resident"""
    placed.place(backend(PRIVATE, "member", "Team"))
    assert placed.holds("member", "@use_backend", PRIVATE) and placed.holds(RESIDENT, "@use_backend", PRIVATE)
    assert not placed.holds(OTHER_RESIDENT, "@use_backend", PRIVATE)
    # Being in the use scope gives no way to manage the backend or hand it on.
    assert not placed.holds("member", "@admin", PRIVATE)


def test_changing_the_use_scope_swaps_its_entries_and_keeps_the_registrant(placed):
    """使用范围改变时旧范围的表项换成新范围的；登记人的管理权不变"""
    placed.place(backend(PUBLIC, EVERYONE))
    assert placed.holds("member", "@use_backend", PUBLIC)
    placed.place(backend(PUBLIC, OTHER_RESIDENT))
    assert not placed.holds("member", "@use_backend", PUBLIC) and not placed.holds(RESIDENT, "@use_backend", PUBLIC)
    assert placed.holds(OTHER_RESIDENT, "@use_backend", PUBLIC) and placed.holds("owner", "@admin", PUBLIC)
    placed.place(backend(PUBLIC, EVERYONE))
    assert placed.holds("member", "@use_backend", PUBLIC) and placed.holds(RESIDENT, "@use_backend", PUBLIC)


def test_a_backend_made_for_an_existing_account_is_public_and_has_no_registrant(placed):
    """为已有账号补登记的 AI 接入对所有人可用、没有登记人；重复对账不产生新 ID，删除账号后撤销"""
    first = aibackend_store.reconcile({"account:codex_one": "codex_one", "api:kimi_primary": "kimi_primary"})
    assert aibackend_store.reconcile({"account:codex_one": "codex_one", "api:kimi_primary": "kimi_primary"}) == first
    record = aibackend_store.get(first["account:codex_one"])
    assert record["grantees"] == [EVERYONE] and "created_by" not in record
    assert placed.holds("member", "@use_backend", record["resource_id"]) and placed.holds(RESIDENT, "@use_backend", record["resource_id"])
    assert not placed.holds("member", "@admin", record["resource_id"]) and placed.holds("root", "@admin", record["resource_id"])
    assert aibackend_store.reconcile({"api:kimi_primary": "kimi_primary"}) == {"api:kimi_primary": first["api:kimi_primary"]}
    assert aibackend_store.by_key("account:codex_one") is None
    assert not placed.holds("member", "@use_backend", record["resource_id"])


def test_a_registered_account_names_its_registrant_and_routes_share_their_api_backend(placed):
    """登记账号的调用者成为登记人；调用同一模型 API 的各条路线属于同一个 AI 接入"""
    own = aibackend_store.ensure(aibackend_store.registration_key({"account_id": "codex_mine", "kind": "subscription_login"}),
                                 actor="owner")
    assert own["created_by"] == "owner" and placed.holds("owner", "@admin", own["resource_id"])
    # Registering it again keeps the first registrant.
    assert aibackend_store.ensure("account:codex_mine", actor="member")["created_by"] == "owner"
    routes = [{"account_id": name, "kind": "api_profile", "config": {"api_id": "kimi_primary"}} for name in ("kimi_a", "kimi_b")]
    assert {aibackend_store.registration_key(row) for row in routes} == {aibackend_store.api_key("kimi_primary")}
