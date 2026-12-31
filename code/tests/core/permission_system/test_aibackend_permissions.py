"""AI backend permissions under the default PAR scheme.

Registration records the creator. The use scope grants @use, while operators
have @full on infrastructure. An explicit @manage grant does not confer @use.

:module: security.identity-access
:design: decision_600ae27b0538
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
    """默认方案将 AI 接入放在共享基础设施下，管理员有完整权限，使用范围授予使用权"""
    from management_portal.permission_system.scheme.repository import builtin_documents

    document = builtin_documents()["default"]
    actions = {node["id"]: node for node in document["trees"]["A"]["nodes"]}
    resources = {node["id"]: node for node in document["trees"]["R"]["nodes"]}
    rules = {entry["id"]: entry for entry in document["entries"]}
    assert actions["@use"]["parent"] == "@full"
    assert (resources["@backends"]["parent"], resources["@backends"]["each"]) == ("@ai_backends", "aibackend")
    assert resources["@ai_backends"]["parent"] == "@infrastructure"
    assert actions["@manage"]["parent"] == "@full"
    maintenance = rules["maintain_infrastructure"]
    assert (maintenance["p"], maintenance["a"], maintenance["r"]) == ("@operators", "@full", "@infrastructure")
    scope = rules["aibackend_grantees"]
    assert (scope["relation"], scope["a"], scope["r"]) == ("grantees", "@use", "@backends")
    # No rule opens every backend at once: a public backend is public by its own use scope.
    assert not [entry for entry in document["entries"] if entry.get("r") == "@backends" and "p" in entry]


def test_a_public_backend_is_used_by_everyone_and_managed_by_its_registrant(placed):
    """所有人都能使用公开接入，登记人获得明确授权后能管理"""
    placed.place(backend(PUBLIC, EVERYONE))
    for principal in ("owner", "member", "root", RESIDENT, OTHER_RESIDENT):
        assert placed.holds(principal, "@use", PUBLIC)
    assert not placed.holds("owner", "@manage", PUBLIC)
    placed.grant("owner", PUBLIC, "@manage")
    assert placed.holds("owner", "@manage", PUBLIC) and placed.holds("root", "@manage", PUBLIC)
    for principal in ("member", RESIDENT):
        assert not placed.holds(principal, "@manage", PUBLIC)


def test_a_private_backend_is_used_only_by_those_who_manage_it(placed):
    """空使用范围下管理员能用，单独授予登记人管理权不会授予使用权"""
    placed.place(backend(PRIVATE))
    assert placed.holds("root", "@use", PRIVATE)
    assert not placed.holds("owner", "@use", PRIVATE)
    placed.grant("owner", PRIVATE, "@manage")
    assert placed.holds("owner", "@manage", PRIVATE)
    assert not placed.holds("owner", "@use", PRIVATE)
    placed.grant("owner", PRIVATE, "@use")
    assert placed.holds("owner", "@use", PRIVATE)
    for principal in ("member", RESIDENT, OTHER_RESIDENT):
        assert not placed.holds(principal, "@use", PRIVATE)


def test_the_use_scope_names_users_residents_lineages_and_projects(placed):
    """使用范围可以点名 User、Resident、Lineage 或 Project；Project 覆盖其中全部 Resident"""
    placed.place(backend(PRIVATE, "member", "Team"))
    assert placed.holds("member", "@use", PRIVATE) and placed.holds(RESIDENT, "@use", PRIVATE)
    assert not placed.holds(OTHER_RESIDENT, "@use", PRIVATE)
    # Being in the use scope gives no way to manage the backend or hand it on.
    assert not placed.holds("member", "@manage", PRIVATE)


def test_changing_the_use_scope_swaps_its_entries_and_keeps_the_registrant(placed):
    """使用范围改变时旧范围的表项换成新范围的；登记人的管理权不变"""
    placed.place(backend(PUBLIC, EVERYONE))
    placed.grant("owner", PUBLIC, "@manage")
    assert placed.holds("member", "@use", PUBLIC)
    placed.place(backend(PUBLIC, OTHER_RESIDENT))
    assert not placed.holds("member", "@use", PUBLIC) and not placed.holds(RESIDENT, "@use", PUBLIC)
    assert placed.holds(OTHER_RESIDENT, "@use", PUBLIC) and placed.holds("owner", "@manage", PUBLIC)
    assert not placed.holds("owner", "@use", PUBLIC)
    placed.place(backend(PUBLIC, EVERYONE))
    assert placed.holds("member", "@use", PUBLIC) and placed.holds(RESIDENT, "@use", PUBLIC)


def test_a_backend_made_for_an_existing_account_is_public_and_has_no_registrant(placed):
    """为已有账号补登记的 AI 接入对所有人可用、没有登记人；重复对账不产生新 ID，删除账号后撤销"""
    first = aibackend_store.reconcile({"account:codex_one": "codex_one", "api:kimi_primary": "kimi_primary"})
    assert aibackend_store.reconcile({"account:codex_one": "codex_one", "api:kimi_primary": "kimi_primary"}) == first
    record = aibackend_store.get(first["account:codex_one"])
    assert record["grantees"] == [EVERYONE] and "created_by" not in record
    assert placed.holds("member", "@use", record["resource_id"]) and placed.holds(RESIDENT, "@use", record["resource_id"])
    assert not placed.holds("member", "@manage", record["resource_id"]) and placed.holds("root", "@manage", record["resource_id"])
    assert aibackend_store.reconcile({"api:kimi_primary": "kimi_primary"}) == {"api:kimi_primary": first["api:kimi_primary"]}
    assert aibackend_store.by_key("account:codex_one") is None
    assert not placed.holds("member", "@use", record["resource_id"])


def test_a_registered_account_names_its_registrant_and_routes_share_their_api_backend(placed):
    """登记账号的调用者成为登记人；调用同一模型 API 的各条路线属于同一个 AI 接入"""
    own = aibackend_store.ensure(aibackend_store.registration_key({"account_id": "codex_mine", "kind": "subscription_login"}),
                                 actor="owner")
    assert own["created_by"] == "owner"
    assert not placed.holds("owner", "@manage", own["resource_id"])
    assert placed.holds("root", "@manage", own["resource_id"])
    # Registering it again keeps the first registrant.
    assert aibackend_store.ensure("account:codex_mine", actor="member")["created_by"] == "owner"
    routes = [{"account_id": name, "kind": "api_profile", "config": {"api_id": "kimi_primary"}} for name in ("kimi_a", "kimi_b")]
    assert {aibackend_store.registration_key(row) for row in routes} == {aibackend_store.api_key("kimi_primary")}


def test_account_instructions_are_judged_on_the_backend_of_the_account(placed, monkeypatch):
    """账号与模型 API 指令在所属接入上分别检查 @manage 和 @use"""
    from management_portal import permission_system
    from management_portal.execution.accounts import backends

    mine = aibackend_store.ensure("account:codex_mine", actor="owner")["resource_id"]
    shared = aibackend_store.ensure("api:kimi_primary", grantees=(EVERYONE,))["resource_id"]
    monkeypatch.setattr(backends, "account_backends", lambda ids, arguments=None: {"codex_mine": {"aibackend": mine}})
    monkeypatch.setattr(backends, "api_backends", lambda ids, arguments=None: {"kimi_primary": {"aibackend": shared}})
    account, api = {"account_id": "codex_mine"}, {"api_id": "kimi_primary"}
    assert not permission_system.allows("owner", "UpdateProviderAccount", account)
    placed.grant("owner", mine, "@manage")
    assert not permission_system.allows("owner", "CheckProviderAccount", account)
    placed.grant("owner", mine, "@use")
    for instruction in ("UpdateProviderAccount", "DeleteProviderAccount", "CreateProviderAccountLogin", "CheckProviderAccount"):
        assert permission_system.allows("owner", instruction, account) and permission_system.allows("root", instruction, account)
        assert not permission_system.allows("member", instruction, account)
        assert not permission_system.allows(RESIDENT, instruction, account)
    for principal in ("owner", "member", RESIDENT):
        assert permission_system.allows(principal, "CompleteChat", api)
        assert not permission_system.allows(principal, "UpdateModelApi", api)
    assert permission_system.allows("root", "DeleteModelApi", api)
    # Everyone registers; looking through the host's directories stays with those who manage shared resources.
    for principal in ("member", RESIDENT):
        assert permission_system.allows(principal, "RegisterProviderAccount", {}) and permission_system.allows(principal, "CreateModelApi", {})
        assert not permission_system.allows(principal, "BrowseProviderAccountDirectories", {})
    assert permission_system.allows("root", "BrowseProviderAccountDirectories", {})


def test_setting_the_use_scope_replaces_it_and_refuses_unknown_principals(placed):
    """SetBackendUseScope 整体替换使用范围，重复提交不产生变化；不认识的对象被拒绝"""
    backend_id = aibackend_store.ensure("account:codex_mine", actor="owner")["resource_id"]
    assert not placed.holds("member", "@use", backend_id)
    record = aibackend_store.set_grantees(backend_id, [EVERYONE])
    assert record["grantees"] == [EVERYONE] and placed.holds("member", "@use", backend_id) and placed.holds(RESIDENT, "@use", backend_id)
    assert aibackend_store.set_grantees(backend_id, [EVERYONE])["version"] == record["version"]
    narrowed = aibackend_store.set_grantees(backend_id, ["member", OTHER_RESIDENT])
    assert narrowed["grantees"] == sorted(["member", OTHER_RESIDENT]) and narrowed["version"] == record["version"] + 1
    assert placed.holds("member", "@use", backend_id) and placed.holds(OTHER_RESIDENT, "@use", backend_id)
    assert not placed.holds(RESIDENT, "@use", backend_id)
    with pytest.raises(ValueError):
        aibackend_store.set_grantees(backend_id, ["nobody_registered"])
    assert aibackend_store.set_grantees(backend_id, [])["grantees"] == []
    for principal in ("member", OTHER_RESIDENT, "owner"):
        assert not placed.holds(principal, "@use", backend_id)
    assert placed.holds("root", "@use", backend_id)


def test_access_reports_what_each_caller_may_do_and_hides_the_scope_from_users(placed):
    """账号列表按调用者过滤：只有使用范围内的人和管理者看得到；使用范围只对管理者返回"""
    from management_portal.execution.accounts import backends

    mine = aibackend_store.ensure("account:codex_mine", actor="owner", grantees=("member",))
    placed.grant("owner", mine["resource_id"], "@manage")
    aibackend_store.ensure("account:codex_site", grantees=(EVERYONE,))
    keys = ["account:codex_mine", "account:codex_site"]
    owner, member, other = (backends.access(actor, keys) for actor in ("owner", "member", RESIDENT))
    assert owner["account:codex_mine"]["manage"] and owner["account:codex_mine"]["use_scope"] == ["member"]
    assert not owner["account:codex_mine"]["use"]
    assert member["account:codex_mine"] == {"aibackend_id": owner["account:codex_mine"]["aibackend_id"], "use": True, "manage": False}
    assert not other["account:codex_mine"]["use"] and other["account:codex_site"]["use"]
    rows = [{"account_id": "codex_mine"}, {"account_id": "codex_site"}, {"account_id": "builtin_without_backend"}]
    assert [row["account_id"] for row in backends.home_rows(RESIDENT, rows)] == ["codex_site", "builtin_without_backend"]
    assert [row["account_id"] for row in backends.home_rows("member", rows)] == ["codex_mine", "codex_site", "builtin_without_backend"]


def test_a_resident_runs_only_on_accounts_whose_backend_it_may_use(placed, monkeypatch):
    """Resident 开始工作前按它自己的使用权判定所用账号；自动选号与额度切换只考虑它能用的账号"""
    from management_portal.execution.accounts import backends, registration_store
    from management_portal.society_service.resident import default_backend
    from management_portal.society_service.resident.account_policy import fallback_account

    rows = [{"account_id": "codex_mine", "provider": "codex", "kind": "subscription_login", "route_id": "mine", "config": {}},
            {"account_id": "codex_site", "provider": "codex", "kind": "subscription_login", "route_id": "site", "config": {}}]
    monkeypatch.setattr(registration_store, "registrations",
                        lambda provider=None: [row for row in rows if provider in (None, row["provider"])])
    monkeypatch.setattr(registration_store, "backend_registrations", lambda ids: rows)
    mine = aibackend_store.ensure("account:codex_mine", actor="owner", grantees=("Team",))
    aibackend_store.ensure("account:codex_site", grantees=(EVERYONE,))
    inside, outside = {"resident_id": RESIDENT}, {"resident_id": OTHER_RESIDENT}
    default_backend.require_backend_use(inside, "codex", "mine")
    default_backend.require_backend_use(outside, "codex", "site")
    with pytest.raises(default_backend.BackendUseDenied, match=mine["resource_id"]):
        default_backend.require_backend_use(outside, "codex", "mine")
    # A route that names no registered account has no backend to judge.
    default_backend.require_backend_use(outside, "codex", "builtin")
    samples = [{"account_id": "codex_mine"}, {"account_id": "codex_site"}, {"account_id": "unregistered"}]
    assert [item["account_id"] for item in backends.usable(OTHER_RESIDENT, samples)] == ["codex_site", "unregistered"]
    assert [item["account_id"] for item in backends.usable(RESIDENT, samples)] == ["codex_mine", "codex_site", "unregistered"]
    # Withdrawing the Project from the use scope stops its Residents at their next piece of work.
    aibackend_store.set_grantees(mine["resource_id"], [])
    with pytest.raises(default_backend.BackendUseDenied):
        default_backend.require_backend_use(inside, "codex", "mine")

    def observed(account_id, route):
        return {"account_id": account_id, "provider": "codex", "kind": "subscription_login", "backend_route_id": route,
                "enabled": True, "login_state": "logged_in", "max_concurrency": 4,
                "selection_catalog": {"fresh": True, "models": ["m"], "efforts_by_model": {}},
                "quota_reserve": {"status": "available", "fresh": True, "remaining": 80, "close_threshold": {"metric": "percent"}}}
    accounts = [observed("codex_site", "site"), observed("codex_mine", "mine")]
    assert fallback_account(accounts, "codex", "site", [], model="m")["account_id"] == "codex_mine"
    assert fallback_account(accounts, "codex", "site", [], model="m", principal=OTHER_RESIDENT) == {}


def test_the_backend_picker_offers_only_accounts_the_principal_may_use(placed, monkeypatch):
    """Resident 设置里的账号选择只列出该 Resident（新建时为创建者）能用的账号"""
    from management_portal.execution.accounts import backends, registration_store

    rows = [{"account_id": name, "provider": "codex", "kind": "subscription_login", "route_id": name, "config": {}}
            for name in ("codex_mine", "codex_site")]
    monkeypatch.setattr(registration_store, "registrations", lambda provider=None: rows)
    monkeypatch.setattr(registration_store, "backend_registrations", lambda ids: registration_store.registrations())
    aibackend_store.ensure("account:codex_mine", actor="owner", grantees=("owner",))
    aibackend_store.ensure("account:codex_site", grantees=(EVERYONE,))
    catalog = {"models": ["m"], "backends": [{"backend": "codex", "recommended_route": "codex_mine", "routes": [
        {"account_id": "codex_mine", "backend_route_id": "codex_mine"}, {"account_id": "codex_site", "backend_route_id": "codex_site"}]}]}
    offered = lambda principal: [route["account_id"] for route in backends.offered(principal, catalog)["backends"][0]["routes"]]
    assert offered("owner") == ["codex_mine", "codex_site"] and offered(RESIDENT) == ["codex_site"]
    assert backends.offered(RESIDENT, catalog)["backends"][0]["recommended_route"] is None
    assert backends.offered("owner", catalog)["backends"][0]["recommended_route"] == "codex_mine"
    assert backends.offered(RESIDENT, {"models": ["m"]}) == {"models": ["m"]}


@pytest.mark.parametrize("resident_id", ["", RESIDENT])
def test_browser_and_isa_pick_routes_for_the_target_principal(placed, monkeypatch, resident_id):
    from types import SimpleNamespace
    from urllib.parse import urlencode, urlparse
    from management_portal.execution.accounts import registration_store
    from management_portal.web import http_agent_workbench as http, native_view_isa as isa

    rows = [{"account_id": account, "provider": "codex", "route_id": account,
             "kind": "subscription_login", "config": {}} for account in ("private", "public")]
    monkeypatch.setattr(registration_store, "registrations", lambda provider=None: rows)
    monkeypatch.setattr(registration_store, "backend_registrations", lambda ids: registration_store.registrations())
    aibackend_store.ensure("account:private", actor="owner", grantees=("owner",))
    aibackend_store.ensure("account:public", grantees=(EVERYONE,))
    catalog = {"backends": [{"backend": "codex", "recommended_route": "private", "routes": [
        {"account_id": row["account_id"], "backend_route_id": row["route_id"]} for row in rows]}]}
    monkeypatch.setattr(http.web_clients.execution_api, "runtime_catalog", lambda **kwargs: catalog)
    monkeypatch.setattr(http.web_clients.resident_api, "get_resident_runtime_route", lambda rid, actor: {})
    monkeypatch.setattr(http.http_responses, "_serve_json", lambda request, status, body: body)
    args = {"include_backends": True, "resident_id": resident_id}
    browser = http.AgentWorkbenchHttp().runtime_catalog(None, urlparse("/?" + urlencode(args)), "owner")
    native = isa.runtime_catalog(SimpleNamespace(caller="owner", argument=args.get))
    assert browser == native
    entry = browser["backends"][0]
    assert [route["account_id"] for route in entry["routes"]] == (["public"] if resident_id else ["private", "public"])
    assert entry["recommended_route"] == (None if resident_id else "private")


def test_batched_account_elements_and_sidebar_reads_match_scalar_decisions(placed, monkeypatch):
    from time import perf_counter
    from management_portal import permission_system

    owner = permission_system.active()
    original = owner._decide_built
    batches = []
    def observe(*args, **kwargs):
        batches.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(owner, "_decide_built", observe)
    actor = "member"
    pairs = [(action, backend) for backend in (PUBLIC, PRIVATE)
             for action in ("CheckProviderAccount", "UpdateProviderAccount")]
    calls = [{"lineage_id": LINEAGE}, {"lineage_id": "lineage_ffffffffffff"}]
    for label, scalar, batched, requests in (
        ("account_elements", lambda pair: permission_system.allows_elements(actor, [pair]),
         lambda: permission_system.element_decisions(actor, pairs), pairs),
        ("sidebar_authorization", lambda args: permission_system.allows(actor, "GetLineage", args),
         lambda: permission_system.allows_calls(actor, "GetLineage", calls), calls),
    ):
        batches.clear()
        start = perf_counter()
        expected = [scalar(item) for item in requests]
        elapsed = perf_counter() - start
        count = len(batches)
        batches.clear()
        start = perf_counter()
        assert batched() == expected
        print(f"{label} scalar={count}/{elapsed*1000:.1f}ms batch={len(batches)}/{(perf_counter()-start)*1000:.1f}ms")
        assert count == len(requests)
        assert len(batches) == 1


def test_backend_reads_are_batched_without_repair(placed, monkeypatch):
    from management_portal.execution.accounts import backends
    from management_portal.resources import aibackend_store

    known = aibackend_store.ensure('account:one', actor='owner')
    calls = []
    by_keys = aibackend_store.by_keys
    def lookup(keys):
        calls.append(list(keys))
        return by_keys(calls[-1])
    def unexpected(*args, **kwargs):
        pytest.fail('List reads cannot scan or create backends')
    monkeypatch.setattr(aibackend_store, 'by_keys', lookup)
    monkeypatch.setattr(aibackend_store, 'backends', unexpected)
    monkeypatch.setattr(aibackend_store, 'ensure', unexpected)
    keys = ['account:one', 'account:orphan', 'account:one']
    flags = backends.access('owner', iter(keys))
    assert flags['account:one']['aibackend_id'] == known['resource_id']
    assert flags['account:orphan'] == {'use': False, 'manage': False}
    assert calls == [keys[:2]]
    monkeypatch.setattr(backends.registration_store, 'backend_registrations',
                        lambda ids: [{'account_id': i, 'kind': 'subscription_login'} for i in ids])
    assert backends.account_backends(['one', 'orphan']) == {'one': {'aibackend': known['resource_id']}}
    assert calls == [keys[:2], keys[:2]]


def test_account_and_api_bindings_read_the_requested_registrations(placed, monkeypatch):
    from management_portal.execution.accounts import backends, registration_store
    from management_portal.execution.providers import model_api_store
    from management_portal.resources import aibackend_store

    with registration_store.registration_write() as connection:
        connection.execute(
            "INSERT INTO registrations (account_id, provider, kind, config, max_concurrency, version, "
            "created_at, created_by, updated_at, updated_by) "
            "SELECT 'binding-' || i, 'p', 'api_profile', jsonb_build_object('api_id','shared'), "
            "1, 1, now(), 'owner', now(), 'owner' FROM generate_series(1, 50) i"
        )
    with model_api_store.database().transaction('test') as connection:
        connection.execute("INSERT INTO apis (api_id,position,version,updated_at,updated_by) "
                           "VALUES ('shared',1,1,now(),'owner'),('other',2,1,now(),'owner')")
    shared = backends.api_registered("shared", "owner")["resource_id"]
    def forbid(*args, **kwargs):
        pytest.fail("catalog or individual fetch in batch binding")
    monkeypatch.setattr(registration_store, "registrations", forbid)
    monkeypatch.setattr(registration_store, "registration", forbid)
    monkeypatch.setattr(model_api_store, "apis", forbid)
    monkeypatch.setattr(aibackend_store, "ensure", forbid)
    keys = [f"binding-{i}" for i in range(1, 51)]
    assert backends.account_backends([*keys, "unregistered"]) == {i: {"aibackend": shared} for i in keys}
    assert backends.api_backends(["shared", "shared", "unknown"]) == {"shared": {"aibackend": shared}}


def test_backend_permission_failure_stops_admission(monkeypatch):
    from management_portal.execution.accounts import backends
    from management_portal.society_service.resident import default_backend
    def failed(*args):
        raise TimeoutError("permission store failed")
    monkeypatch.setattr(backends, "may_use", failed)
    with pytest.raises(TimeoutError):
        default_backend.require_backend_use({"resident_id": "resident_test"}, "codex", "one")


def test_registered_identity_cannot_bypass_backend_judgment(placed, monkeypatch):
    from management_portal.execution.accounts import backends, registration_store
    from management_portal.society_service.resident import default_backend

    row = {"account_id": "missing", "provider": "codex", "kind": "subscription_login", "route_id": "orphan"}
    monkeypatch.setattr(registration_store, "registrations", lambda provider: [row])
    monkeypatch.setattr(registration_store, "backend_registrations", lambda ids: [row])
    assert backends.usable(RESIDENT, [row]) == []
    with pytest.raises(RuntimeError, match="缺少 AI 接入"):
        default_backend.require_backend_use({"resident_id": RESIDENT}, "codex", "orphan")
    with monkeypatch.context() as broken:
        broken.setitem(row, "kind", "api_profile")
        with pytest.raises(RuntimeError, match="缺少 AI 接入标识"):
            default_backend.require_backend_use({"resident_id": RESIDENT}, "codex", "orphan")
    aibackend_store.ensure("account:missing", grantees=(EVERYONE,))

    def failed(*args):
        raise TimeoutError("permission store failed")

    monkeypatch.setattr("management_portal.permission_system.element_decisions", failed)
    with pytest.raises(TimeoutError):
        default_backend.require_backend_use({"resident_id": RESIDENT}, "codex", "orphan")
    with pytest.raises(TimeoutError):
        backends.usable(RESIDENT, [row])
