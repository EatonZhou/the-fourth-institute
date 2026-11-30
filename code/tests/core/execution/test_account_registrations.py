"""执行账号登记、角色与迁移的数据库契约。

:module: execution.providers
:importance: P1
"""
import pytest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from management_portal.hatg.contracts import InstructionError


def test_registration_versions_and_roles(tmp_path):
    """账号登记保持审计、版本冲突和显式角色映射。"""
    from management_portal.execution.accounts import registrations as store
    row = store.create_registration({"account_id": "codex_test", "provider": "codex",
                                     "kind": "subscription_login", "route_id": "test",
                                     "config": {"account_dir": str(tmp_path / "accounts" / "codex_test")}}, "alice")
    assert row["version"] == 1
    assert row["max_concurrency"] == 10
    assert 'directory_origin' not in row
    assert row['directory_owner'] == 'host'
    assert store.registration("codex_test")["created_by"] == "alice"
    assert store.create_registration(row, "bob") is None
    changed = store.update_registration("codex_test", {"enabled": False}, 1, "bob")
    assert changed["version"] == 2 and changed["enabled"] is False
    with pytest.raises(InstructionError) as error:
        store.update_registration("codex_test", {"enabled": True}, 1, "alice")
    assert error.value.code == "instruction.version_conflict"
    store.update_registration("codex_test", {"enabled": True}, 2, "bob")
    store.update_role("coding", "codex_test", "model", "high", 0, "alice")
    role = store.resolve_role("coding")
    assert role["account_id"] == "codex_test"
    store.update_role("retired", "codex_test", "", "", 0, "alice")
    with store.database().transaction() as connection:
        connection.execute("UPDATE backend_roles SET role='default' WHERE role='retired'")
    store._database.cache_clear()
    assert {r["role"] for r in store.roles()} == {"coding"}
    with store.database().read() as connection:
        # Legacy direct rows remain physically present, but are not exposed as
        # a selectable role by the owner API.
        assert connection.execute("SELECT role FROM backend_roles WHERE role='default'").fetchone()["role"] == "default"
    assert store.registration("codex_test")["enabled"]
    with pytest.raises(InstructionError, match="角色不存在"):
        store.resolve_role("unknown")
    with pytest.raises(InstructionError, match="默认后端已移除"):
        store.update_role("default", "codex_test", "model", "", 0, "alice")
    with pytest.raises(InstructionError):
        store.update_role("coding", "codex_test", "model", "low", 0, "bob")


def test_registrations_list_owned_accounts_before_api_profiles(tmp_path):
    """同一 provider 内，后登记的登录账号排在 api_profile 账号之前。"""
    from management_portal.execution.accounts import registrations as store
    store.create_registration({"account_id": "claude_first", "provider": "claude", "kind": "subscription_login",
                               "route_id": "first", "config": {"account_dir": str(tmp_path / "claude_first")}}, "alice")
    store.create_registration({"account_id": "relay_primary", "provider": "claude", "kind": "api_profile",
                               "route_id": "relay_primary", "config": {"api_id": "relay_primary"}}, "alice")
    store.create_registration({"account_id": "claude_second", "provider": "claude", "kind": "subscription_login",
                               "route_id": "second", "config": {"account_dir": str(tmp_path / "claude_second")}}, "alice")
    order = [row["account_id"] for row in store.registrations("claude")]
    assert order.index("claude_first") < order.index("claude_second") < order.index("relay_primary")


def test_account_routing_flags_are_replaced_by_role_selection(tmp_path):
    from management_portal.execution.accounts import registrations as store
    data = {"account_id": "codex_one", "provider": "codex", "kind": "subscription_login",
            "config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}}
    for flag in ({"is_default": True}, {"fallback_account_ids": ["two"]}):
        with pytest.raises(InstructionError):
            store.create_registration({**data, "config": {**data["config"], **flag}}, "alice")
    store.create_registration(data, "alice")
    role = store.update_role("coding", "codex_one", "m", "", 0, "alice")
    assert role["account_selection"] == "auto"
    assert store.role_configuration("coding")["runtime_settings"]["account_selection"] == "auto"
    role = store.update_role("coding", "codex_one", "m", "", 1, "alice", "fixed")
    assert role["account_selection"] == "fixed"
    with pytest.raises(ValueError):
        store.update_role("coding", "codex_one", "m", "", 2, "alice", "random")


@pytest.mark.isolated_storage_shape
@pytest.mark.parametrize('existing', [False, True])
def test_host_account_upgrade_and_unregister_preserve_files(tmp_path, existing):
    from management_portal.execution.accounts import registrations as store
    home = tmp_path / 'host-account'
    if existing:
        home.mkdir(mode=0o700)
        (home / 'host-data').write_text('host owned')
    row = store.create_registration({
        'account_id': 'codex_host', 'provider': 'codex', 'kind': 'subscription_login',
        'config': {'account_dir': str(home)},
    }, 'alice')
    (home / 'after-registration').write_text('host owned too')
    database = store.database()
    with database.transaction() as connection:
        connection.execute("ALTER TABLE registrations ADD COLUMN directory_origin TEXT "
                           "GENERATED ALWAYS AS ('adopted'::text) STORED")
    # A fresh owner instance reads an old schema without leaking legacy columns.
    store._database.cache_clear()
    upgraded = store.registration('codex_host')
    assert upgraded == row
    assert upgraded['directory_owner'] == 'host'
    assert 'directory_origin' not in upgraded
    assert store.delete_registration('codex_host')
    assert (home / 'after-registration').read_text() == 'host owned too'
    if existing:
        assert (home / 'host-data').read_text() == 'host owned'


def test_post_upgrade_registration_uses_current_storage_shape(tmp_path):
    """后续同分片注册写入当前表结构"""
    from management_portal.execution.accounts import registrations as store

    view = store.create_registration({
        "account_id": "codex_followup", "provider": "codex", "kind": "subscription_login",
        "config": {"account_dir": str(tmp_path / "followup")},
    }, "alice")
    with store.database().read() as connection:
        row = connection.execute("SELECT * FROM registrations WHERE account_id=%s",
                                 ("codex_followup",)).fetchone()
    assert "directory_origin" not in row
    assert store.registration("codex_followup") == view
    assert view["directory_owner"] == "host"


def test_session_cleanup_excludes_host_account_inside_instance_area():
    from management_common.instance.manifest import current_instance
    from management_portal.execution.session import retention as session_retention; from management_portal.execution.accounts import registrations as store
    root = current_instance().area('provider-state') / 'dsh'
    host = root / 'host-session'
    store.create_registration({
        'account_id': 'codex_host', 'provider': 'codex', 'kind': 'subscription_login',
        'config': {'account_dir': str(host)},
    }, 'alice')
    (host / 'transcript').write_text('keep')
    owned = root / 'owned-session'
    owned.mkdir()
    assert session_retention.released('dsh', 'host-session') == []
    assert session_retention.released('dsh', 'owned-session') == [owned]
    assert (host / 'transcript').read_text() == 'keep'


def test_registration_rejects_invalid_identity_and_sensitive_config(tmp_path):
    """登记拒绝越界目录 ID、无效 Provider 和任意敏感配置。"""
    from management_portal.execution.accounts import registrations as store
    base = {"config": {"account_dir": str(tmp_path / "accounts" / "codex_test")}, "account_id": "codex_test", "provider": "codex", "kind": "subscription_login"}
    for changes in ({"account_id": "../escape"}, {"provider": "missing"},
                    {"config": {"secret": "rejected-placeholder"}}, {"max_concurrency": 0}):
        with pytest.raises(InstructionError):
            store.create_registration({**base, **changes}, "alice")
    assert store.registrations() == []


def test_account_concurrency_writes_require_two_but_legacy_value_remains_readable():
    from management_portal.execution.accounts import registrations as store

    account = {"account_id": "test_capacity", "provider": "opencode", "kind": "service"}
    with pytest.raises(InstructionError, match="max_concurrency"):
        store.create_registration({**account, "max_concurrency": 1}, "alice")
    assert store.registration(account["account_id"]) is None

    row = store.create_registration({**account, "max_concurrency": 2}, "alice")
    assert row["max_concurrency"] == 2
    with store.database().transaction("legacy_fixture") as connection:
        connection.execute("UPDATE registrations SET max_concurrency=1 WHERE account_id=%s", (row["account_id"],))

    assert store.registration(row["account_id"])["max_concurrency"] == 1
    changed = store.update_registration(row["account_id"], {"enabled": False}, row["version"], "alice")
    assert changed["max_concurrency"] == 1
    with pytest.raises(InstructionError, match="max_concurrency"):
        store.update_registration(row["account_id"], {"max_concurrency": 1}, changed["version"], "alice")
    assert store.registration(row["account_id"]) == changed
    changed = store.update_registration(row["account_id"], {"max_concurrency": 2}, changed["version"], "alice")
    assert changed["max_concurrency"] == 2


def test_rejected_registration_does_not_reserve_account_directory(tmp_path, monkeypatch):
    """Invalid names and unsupported hosts fail before either record or directory creation."""
    from management_common import antigravity_platform
    from management_portal.execution.accounts import registrations as store; from management_portal.execution import isa

    monkeypatch.setattr(antigravity_platform, "sys", SimpleNamespace(platform="freebsd"))
    directory = tmp_path / "selected-account"
    arguments = {"account_id": "Gemini Zero", "provider": "antigravity", "kind": "subscription_login",
                 "config": {"account_dir": str(directory)}}
    inv = SimpleNamespace(caller="alice", argument=arguments.get)
    with pytest.raises(InstructionError, match="account_id"):
        isa.register_provider_account(inv)
    assert store.registrations() == [] and not directory.exists()
    arguments["account_id"] = "gemini-zero"
    with pytest.raises(InstructionError, match="当前平台暂不支持"):
        isa.register_provider_account(inv)
    assert store.registrations() == [] and not directory.exists()
    # An existing directory likewise remains untouched and unclaimed.
    directory.mkdir()
    marker = directory / "existing-login"
    marker.write_text("synthetic-login")
    with pytest.raises(InstructionError, match="当前平台暂不支持"):
        store.create_registration(arguments, "alice")
    assert store.registrations() == [] and marker.read_text() == "synthetic-login"


def test_macos_antigravity_registration_keeps_distinct_account_directories(tmp_path, monkeypatch):
    from management_common import antigravity_platform
    from management_portal.execution.accounts import registrations as store

    monkeypatch.setattr(antigravity_platform, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(antigravity_platform, "identify_host", lambda: {"architecture": "aarch64"})
    directories = []
    for account_id in ("agy_one", "agy_two"):
        directory = tmp_path / account_id
        row = store.create_registration({
            "account_id": account_id,
            "provider": "antigravity",
            "kind": "subscription_login",
            "config": {"account_dir": str(directory)},
        }, "alice")
        assert row["config"]["account_dir"] == str(directory)
        assert directory.is_dir()
        directories.append(directory)
    assert not directories[0].samefile(directories[1])


def test_role_blocks_account_deletion(tmp_path, monkeypatch):
    """仍被 Backend 角色使用的账号不能删除。"""
    from management_portal.execution.accounts import registrations as store
    store.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "claude_test")}, "account_id": "claude_test", "provider": "claude", "kind": "subscription_login"}, "alice")
    store.update_role("coding", "claude_test", "model", "", 0, "alice")
    store.update_role("router_fast", "claude_test", "model", "", 0, "alice")
    with pytest.raises(InstructionError) as error:
        store.delete_registration("claude_test")
    assert (error.value.code, error.value.details["reason"]) == ("instruction.conflict", "account.role_in_use")
    assert error.value.details["roles"] == ["coding", "router_fast"]
    from management_portal.execution import isa; from management_portal.execution.accounts import login as account_login, hosting as account_hosting
    def unexpected(*args, **kwargs):
        pytest.fail("A referenced account must not lose login data or its home")
    monkeypatch.setattr(isa, "account_busy_counts", lambda _: {"session_count": 0, "execution_count": 0})
    monkeypatch.setattr(account_login, "delete_login_data", unexpected)
    monkeypatch.setattr(account_hosting, "remove_account_runtime", unexpected)
    with pytest.raises(InstructionError) as refused:
        isa.delete_provider_account(SimpleNamespace(caller="alice", argument={"account_id": "claude_test"}.get))
    assert refused.value.details == error.value.details
    assert store.registration("claude_test") is not None
    assert [row["role"] for row in store.roles()] == ["coding", "router_fast"]


def test_delete_checks_real_session_bindings_and_scheduler_work(tmp_path):
    """删除检查 Provider 会话绑定和 Scheduler 中尚未结束的执行。"""
    from management_common.portal.database import portal_database
    from management_portal.execution import isa
    from management_portal.execution.agent_data.data_store import AgentDataStore
    from management_portal.execution.scheduler.service import Scheduler
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    from management_portal.execution.accounts.adapters import CodexAccounts
    from management_portal.execution.accounts.accounts import ExecutionAccounts
    from management_portal.execution.accounts import registrations as store
    store.create_registration({"account_id": "codex_one", "provider": "codex", "kind": "subscription_login",
                               "route_id": "one", "config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}}, "alice")
    agent = AgentDataStore()
    session = agent.ensure_provider_session(provider="codex", backend_route_id="one", backend_session_id="session",
                                            agent_id="resident_000000000001", actor_ref="alice")
    agent.bind_provider_session("test:binding", session["provider_session_ref"])
    scheduler = Scheduler(accounts=ExecutionAccounts((CodexAccounts(),)))
    scheduler.submit(ExecutionRequest.new(actor="alice", prompt="busy", service_type="agent_session", provider="codex",
                                          operation="turn", session=SessionOptions(mode="persistent", binding_id="test:busy", backend_route_id="one")))
    row = {"account_id": "codex_one", "provider": "codex", "route_id": "one", "config": {}}
    assert isa.account_busy_counts(row) == {"session_count": 1, "execution_count": 1}
    assert isa.account_busy_counts({**row, "route_id": "two"}) == {"session_count": 0, "execution_count": 0}
    # Callers see the vocabulary code; the Backend page reads the reason and the counts from details.
    from types import SimpleNamespace
    from management_portal.hatg.contracts import normalize_error
    with pytest.raises(InstructionError) as refused:
        isa.delete_provider_account(SimpleNamespace(caller="alice", argument={"account_id": "codex_one"}.get))
    error = normalize_error(refused.value)
    assert (error.code, error.http_status) == ("instruction.conflict", 409)
    assert error.details == {"reason": "account.busy", "session_count": 1, "execution_count": 1}


@pytest.mark.parametrize("blocker", [None, "ordinary", "claimed", "requeued", "claim-lock"])
def test_delete_account_cancels_only_its_unclaimed_checks(isolated_portal_case, monkeypatch,
                                                  blocker):
    """确认删除立即撤回本账号未认领的接入检查，仍保护其他执行。"""
    with isolated_portal_case() as tmp_path, ExitStack() as cleanup:
        _assert_delete_account_check_behavior(tmp_path, monkeypatch, cleanup, blocker)


def _assert_delete_account_check_behavior(tmp_path, monkeypatch, cleanup, blocker):
    from management_portal.execution.accounts import hosting as account_hosting, login as account_login, registrations as account_registrations; from management_portal.execution import isa
    from management_portal.execution.accounts.adapters import CodexAccounts
    from management_portal.execution.accounts.accounts import ExecutionAccounts
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    from management_portal.execution.scheduler.service import Scheduler

    def submit(account_id, route, *, check=True):
        probe = ExecutionRequest.new(
            actor="alice", prompt="hello", provider="codex", service_type="agent_session", operation="turn",
            session=SessionOptions(backend_route_id=route),
            metadata={"provider_account_check": {"account_id": account_id}} if check else {},
        )
        scheduler.submit(probe)
        return probe.execution_id

    for account_id in ("codex_one", "codex_two"):
        account_registrations.create_registration(
            {"account_id": account_id, "provider": "codex", "kind": "subscription_login",
             "route_id": account_id.removeprefix("codex_"),
             "config": {"account_dir": str(tmp_path / account_id)}}, "alice",
        )
    scheduler = Scheduler(accounts=ExecutionAccounts((CodexAccounts(),)), quota_reserve_enabled=False)
    cleanup.callback(scheduler.changes.stop_waits)
    protected = (submit("codex_one", "one", check=blocker != "ordinary") if blocker else None)
    if blocker in {"claimed", "requeued"}:
        worker_id = "test-worker"
        capabilities = ["agent_session:codex"]
        scheduler.register_worker(worker_id=worker_id, build_id="test", capabilities=capabilities)
        assert scheduler.claim(worker_id=worker_id, capabilities=capabilities)["execution"]["execution_id"] == protected
        if blocker == "requeued":
            with scheduler.changes.connect() as c:
                c.execute("UPDATE executions SET lease_expires_at = 'epoch' WHERE execution_id = %s", (protected,))
            scheduler.maintain()
    target_check = submit("codex_one", "one")
    other_check = submit("codex_two", "two")
    monkeypatch.setattr(isa, "_SERVER", SimpleNamespace(scheduler=scheduler))
    removed = []
    monkeypatch.setattr(account_hosting, "remove_codex_instance", removed.append)
    monkeypatch.setattr(account_hosting, "remove_account_runtime", lambda *_: None)
    monkeypatch.setattr(account_login, "delete_login_data", lambda *_: None)
    inv = SimpleNamespace(caller="bob", argument={"account_id": "codex_one"}.get,
                          declaration=SimpleNamespace(name="DeleteProviderAccount"))

    def delete():
        with isa.binding().execution_scope(inv):
            return isa.delete_provider_account(inv)

    with ExitStack() as claim:
        if blocker == "claim-lock":
            connection = claim.enter_context(scheduler.changes.connect())
            connection.execute("SELECT execution_id FROM executions WHERE execution_id = %s FOR UPDATE", (protected,))
            executor = claim.enter_context(ThreadPoolExecutor(max_workers=1))
            delete_account = lambda: executor.submit(delete).result(timeout=5)
        else:
            delete_account = delete
        if blocker:
            with pytest.raises(InstructionError) as refused:
                delete_account()
            assert refused.value.details == {"reason": "account.busy", "session_count": 0, "execution_count": 1}
            assert scheduler.snapshot(protected)["status"] == ("claimed" if blocker == "claimed" else "queued")
            assert removed == [] and account_registrations.registration("codex_one")
        else:
            assert delete_account() == {"account_id": "codex_one"}
            assert removed == ["codex_one"] and account_registrations.registration("codex_one") is None
    cancelled = scheduler.snapshot(target_check)
    assert cancelled["status"] == "cancelled"
    assert cancelled["events"][-1]["details"]["actor"] == "bob"
    assert scheduler.snapshot(other_check)["status"] == "queued"


def test_model_api_secret_is_private_file_only(tmp_path, monkeypatch):
    """一次性密钥只进入权限 600 的文件，登记和返回值只保留路径。"""
    from management_portal.execution import isa; from management_portal.execution.accounts import hosting as account_hosting; from management_portal.execution.providers.codex import api_accounts as codex_api_accounts; from management_portal.execution.providers import updates as provider_updates
    from management_portal.execution.schema import install_execution_schema
    from management_common.portal.database import portal_database
    from management_portal.execution.providers import model_api_store
    from tests.support.instance_test_support import select_instance
    secrets = select_instance(monkeypatch, tmp_path / "instance").directory("secrets")
    # Exercise the real busy checks and configuration refresh, but keep the
    # process/service adapters local to this test. No installed Codex or
    # deployed service is needed to rotate a fixture credential.
    install_execution_schema()
    lifecycle = []
    logins = []
    monkeypatch.setattr(provider_updates, "runtime_available", lambda provider: provider == "codex")
    monkeypatch.setattr(account_hosting, "stop_codex_instance", lambda account_id: lifecycle.append(("stop", account_id)))
    monkeypatch.setattr(account_hosting, "start_codex_instance", lambda account_id: lifecycle.append(("start", account_id)))

    def login_process(argv, **kwargs):
        assert argv[-2:] == ["login", "--with-api-key"]
        assert kwargs["input"] == b"rotated-test-placeholder\n"
        assert Path(kwargs["env"]["CODEX_HOME"]).is_relative_to(tmp_path)
        logins.append("rotated")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(codex_api_accounts, "run_process", login_process)
    arguments = {"api_id": "sample", "base_url": "https://invalid.example", "default_model": "sample",
                 "secret": "test-only-placeholder"}
    inv = SimpleNamespace(caller="alice", argument=lambda name, default=None: arguments.get(name, default))
    result = isa.create_model_api(inv)
    path = secrets / "sample.key"
    assert result["api"]["secret_file"] == str(path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert "test-only-placeholder" not in str(model_api_store.apis()) + str(result)
    arguments = {"api_id": "sample", "changes": {}, "secret": "rotated-test-placeholder"}
    result = isa.update_model_api(inv)
    assert result["version"] == 2 and path.read_text() == "rotated-test-placeholder"
    assert path.stat().st_mode & 0o777 == 0o600
    assert "rotated-test-placeholder" not in str(model_api_store.apis()) + str(result)
    accounts = codex_api_accounts.api_accounts("sample")
    assert len(accounts) == 1
    assert lifecycle == [("stop", accounts[0]["account_id"]), ("start", accounts[0]["account_id"])]
    assert logins == ["rotated"]




def test_adapters_derive_explicit_routes_homes_and_capacity(tmp_path, monkeypatch):
    """Codex 路由从登记推导路径并保留容量键，不再维护备用顺序。"""
    from management_portal.execution.accounts import registrations as store
    from management_portal.execution.accounts.adapters import CodexAccounts, CodexRoutes, ClaudeAccounts
    from tests.support.instance_test_support import select_instance
    instance = select_instance(monkeypatch, tmp_path / "instance")
    for name, config in (("one", {}), ("two", {}), ("zero", {})):
        store.create_registration({"account_id": f"codex_{name}", "provider": "codex", "kind": "subscription_login",
                                   "route_id": name, "config": {"account_dir": str(tmp_path / "accounts" / f"codex_{name}"), **config}, "max_concurrency": 12}, "alice")
    routes = CodexRoutes()
    assert routes.get("codex_one").codex_home == tmp_path / "accounts/codex_one"
    assert routes.get("one").socket_path == instance.directory("runtime") / "s/codex-codex_one.sock"
    account = CodexAccounts().resolve("one", {})
    assert (account.account_id, account.route_id, account.capacity_key, account.max_concurrency) == ("codex_one", "one", "codex:one", 12)
    store.create_registration({"account_id": "claude_test", "provider": "claude", "kind": "subscription_login",
                               "route_id": "claude_test", "config": {"account_dir": str(tmp_path / "accounts" / "claude_test"), "models": [{"id": "example"}], "default_model": "example"}}, "alice")
    assert ClaudeAccounts().accounts()[0].account_id == "claude_test"
    from management_portal.execution.providers.claude_provider_catalog import profile, config_directory, catalog
    assert config_directory(profile("claude_test")) == tmp_path / "accounts/claude_test"
    assert catalog("claude_test")["models"] == ["example"]


def test_create_resident_resolves_role_and_keeps_explicit_settings(tmp_path, monkeypatch):
    """创建时解析指定的角色，显式账号和模型优先。"""
    from management_portal.execution.accounts import registrations as store
    from management_portal.society_service.isa import residents
    from management_portal.execution.resident.runtime_settings import normalize_settings
    store.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}, "account_id": "codex_one", "provider": "codex", "kind": "subscription_login", "route_id": "one"}, "alice")
    store.update_role("coding", "codex_one", "role-model", "high", 0, "alice")
    created = []
    def create(lineage, payload, actor):
        created.append(payload)
        return {"resident": {"resident_id": "resident_000000000001"}}
    monkeypatch.setattr(residents, "lineage_resident_nodes", lambda: SimpleNamespace(create_lineage_resident=create))
    monkeypatch.setattr(residents, "_family_to_join", lambda *a: "")
    monkeypatch.setattr(residents, "placement", lambda *a: {})
    args = {"lineage_id": "lineage_000000000001", "title": "test", "backend_role": "missing", "account_id": "two", "settings": {"model": "explicit-model"}}
    inv = SimpleNamespace(caller="alice", argument=lambda name, default=None: args.get(name, default))
    with pytest.raises(InstructionError, match="角色不存在"):
        residents.create_resident(inv)
    args["backend_role"] = "coding"
    result = residents.create_resident(inv)
    assert created[0]["backend_route_id"] == "two"
    settings = normalize_settings(created[0]["runtime_settings"])
    from management_portal.society_service.resident.runtime_payload import runtime_settings_updates_from_payload
    assert runtime_settings_updates_from_payload(created[0]["runtime_settings"])["backend_role"] == "coding"
    from management_portal.execution.providers.catalog import AGENT_PROVIDERS
    AGENT_PROVIDERS["codex"].runtime_adapter().validate_requested_fields(AGENT_PROVIDERS["codex"], created[0]["runtime_settings"])
    from management_portal.execution.resident.runtime_settings import merge_settings
    assert merge_settings({}, created[0]["runtime_settings"])["backend_role"] == "coding"
    assert settings["model"] == "explicit-model" and settings["reasoning_effort"] == "high"
    assert "backend_role_fallback" not in result


def test_creation_initial_values_are_independent_of_caller(monkeypatch):
    from management_portal.society_service.isa import residents
    from management_portal.execution.accounts import registrations as account_registrations
    from management_portal.identity import presentation_store
    monkeypatch.setattr(presentation_store, "preferences", lambda *_: pytest.fail("creation must not read preferences"))
    monkeypatch.setattr(presentation_store, "update_preferences", lambda *_: pytest.fail("creation must not save preferences"))
    monkeypatch.setattr(residents, "_family_to_join", lambda *_: "")
    monkeypatch.setattr(residents, "placement", lambda *_: {})
    configured = {"backend": "claude", "backend_route_id": "one", "runtime_settings": {"model": "standard"}}
    monkeypatch.setattr(account_registrations, "role_configuration", lambda *_: configured)
    created = []
    def create(lineage, payload, actor):
        created.append(payload)
        return {"resident": {"resident_id": "resident_000000000001", **payload}}
    monkeypatch.setattr(residents, "lineage_resident_nodes", lambda: SimpleNamespace(create_lineage_resident=create))
    for caller in ["alice", "bob", "resident_111111111111"]:
        residents.create_resident(SimpleNamespace(caller=caller, argument={}.get))
    assert created[0] == created[1] == created[2]
    assert not created[0].get("backend_route_id")
    args = {"backend_role": "coding", "settings": {"model": "explicit"}}
    residents.create_resident(SimpleNamespace(caller="alice", argument=args.get))
    assert created[-1]["backend"] == "claude"
    assert created[-1]["backend_route_id"] == "one"
    assert created[-1]["runtime_settings"]["model"] == "explicit"


def test_disabling_account_prevents_queued_work_dispatch(tmp_path):
    """停用立即阻止该账号的排队工作，重新启用后可继续派发。"""
    from management_portal.execution.accounts import registrations as store
    from management_portal.execution.accounts.adapters import CodexAccounts
    from management_portal.execution.accounts.accounts import ExecutionAccounts
    from management_portal.execution.scheduler.service import Scheduler
    from management_portal.execution.contracts import ExecutionRequest, SessionOptions
    store.create_registration({"account_id": "codex_one", "provider": "codex", "kind": "subscription_login",
                               "route_id": "one", "config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}}, "alice")
    accounts = ExecutionAccounts((CodexAccounts(),))
    scheduler = Scheduler(accounts=accounts, dispatch_interval_min_seconds=0, dispatch_interval_max_seconds=0)
    scheduler.register_worker(worker_id="test:disable", build_id="test", capabilities=["agent_session:codex"])
    scheduler.submit(ExecutionRequest.new(actor="alice", prompt="queued", service_type="agent_session", provider="codex",
                                          operation="turn", session=SessionOptions(mode="persistent", binding_id="test:disable", backend_route_id="one")))
    store.update_registration("codex_one", {"enabled": False}, 1, "alice")
    assert not scheduler.claim(worker_id="test:disable", capabilities=["agent_session:codex"])["claimed"]
    assert accounts.configuration("codex", "one")["account_status"] == "disabled"
    store.update_registration("codex_one", {"enabled": True}, 2, "alice")
    assert scheduler.claim(worker_id="test:disable", capabilities=["agent_session:codex"])["claimed"]




def test_new_registration_refreshes_scheduler_defaults_without_overwriting_settings(tmp_path):
    """长驻 Scheduler 发现新账号的初始容量与配额，并保留已保存的调度设置。"""
    from management_portal.execution.accounts import registrations as store
    from management_portal.execution.accounts.accounts import default_execution_accounts
    from management_portal.execution.scheduler.service import Scheduler
    store.create_registration({"account_id": "codex_one", "provider": "codex", "kind": "subscription_login",
                               "route_id": "one", "config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}, "max_concurrency": 2}, "alice")
    accounts = default_execution_accounts()
    scheduler = Scheduler(accounts=accounts)
    scheduler.configure_capacity("codex:one", 4, 0, 0, actor="alice")
    store.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "codex_two")}, "account_id": "codex_two", "provider": "codex", "kind": "subscription_login",
                               "route_id": "two", "max_concurrency": 3}, "alice")
    store.update_registration("codex_one", {"max_concurrency": 5}, 1, "alice")
    accounts._refreshed_at = 0
    with scheduler.changes.connect() as connection:
        assert scheduler.capacity.capacity_limit(connection, "codex:two") == 3
        assert scheduler.capacity.capacity_limit(connection, "codex:one") == 4
    assert "codex:two" in scheduler.quota_capacity_keys


def test_disabling_registration_keeps_running_provider_process(tmp_path, monkeypatch):
    """停用阻止派发但不停止正在为既有执行服务的 Provider 进程。"""
    from management_portal.execution.accounts import registrations as store, hosting as host; from management_portal.execution import isa
    store.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}, "account_id": "codex_one", "provider": "codex", "kind": "subscription_login",
                               "route_id": "one"}, "alice")
    stopped = []
    monkeypatch.setattr(host, "stop_codex_instance", stopped.append)
    monkeypatch.setattr(isa, "_registration_public", lambda row, actor: row)
    args = {"account_id": "codex_one", "changes": {"enabled": False}}
    result = isa.update_provider_account_registration(SimpleNamespace(caller="alice", argument=args.get,
                                                                      expected_version_for=lambda account_id: 1))
    assert not result["registration"]["enabled"] and stopped == []




def test_runtime_catalog_handles_empty_or_disabled_accounts(tmp_path):
    """空站点和停用账号不破坏 Backend 目录，既有会话仍可读取停用账号能力。"""
    from management_portal.execution.accounts import registrations as store
    from management_portal.execution.accounts.accounts import default_execution_accounts
    from management_portal.execution.providers.claude_provider_catalog import profile
    catalog = default_execution_accounts().runtime_catalog(include_backends=True)
    assert all(not row["routes"] for row in catalog["backends"])
    store.create_registration({"account_id": "codex_one", "provider": "codex", "kind": "subscription_login",
                               "route_id": "one", "enabled": False, "config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}}, "alice")
    store.create_registration({"account_id": "claude_one", "provider": "claude", "kind": "subscription_login",
                               "route_id": "claude_one", "enabled": False,
                               "config": {"account_dir": str(tmp_path / "accounts" / "claude_one"), "models": [{"id": "sample"}], "default_model": "sample"}}, "alice")
    accounts = default_execution_accounts()
    assert all(not row["routes"] for row in accounts.runtime_catalog(include_backends=True)["backends"])
    assert accounts.runtime_catalog("claude_one")["models"] == ["sample"]
    assert accounts.configuration("claude", "claude_one")["account_status"] == "disabled"
    with pytest.raises(ValueError):
        profile("claude_one")
















def test_registration_and_role_updates_read_version_from_call_envelope(tmp_path, monkeypatch):
    """登记与角色更新从信封读取标量或对象版本：省略时直接更新，过期时返回版本冲突。"""
    from management_portal.execution.accounts import registrations as store; from management_portal.execution import isa
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.hatg.contracts import InstructionCall
    from management_portal.hatg.kernel import Invocation
    catalog = instruction_catalog()
    for name in ("UpdateProviderAccountRegistration", "UpdateBackendRole"):
        assert "expected_version" not in catalog[name].parameter_map
    assert "backend_role" in catalog["UpdateBackendRole"].parameter_map
    assert "role" not in catalog["UpdateBackendRole"].parameter_map
    store.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "codex_test")}, "account_id": "codex_test", "provider": "codex", "kind": "subscription_login",
                               "route_id": "test"}, "alice")
    monkeypatch.setattr(isa, "_registration_public", lambda row, actor: row)
    def invoke(name, arguments, expected):
        return Invocation(catalog[name], InstructionCall(name, arguments, expected_version=expected),
                          SimpleNamespace(caller="alice"), "test-version-envelope")
    args = {"account_id": "codex_test", "changes": {"max_concurrency": 3}}
    result = isa.update_provider_account_registration(invoke("UpdateProviderAccountRegistration", args, {"codex_test": 1}))
    assert result["registration"]["version"] == 2
    with pytest.raises(InstructionError) as conflict:
        isa.update_provider_account_registration(invoke("UpdateProviderAccountRegistration", args, 1))
    assert conflict.value.code == "instruction.version_conflict"
    assert conflict.value.details == {"object_id": "codex_test", "expected_version": 1, "current_version": 2}
    result = isa.update_provider_account_registration(invoke("UpdateProviderAccountRegistration", args, None))
    assert result["registration"]["version"] == 3
    with pytest.raises(InstructionError) as malformed:
        isa.update_provider_account_registration(invoke("UpdateProviderAccountRegistration", args, "3"))
    assert malformed.value.code == "instruction.invalid_arguments"
    args = {"backend_role": "coding", "account_id": "codex_test", "model": "sample"}
    role = isa.update_backend_role(invoke("UpdateBackendRole", args, 0))["role"]
    assert role["role"] == "coding" and role["version"] == 1
    assert isa.update_backend_role(invoke("UpdateBackendRole", args, {"coding": 1}))["role"]["version"] == 2
    with pytest.raises(InstructionError) as conflict:
        isa.update_backend_role(invoke("UpdateBackendRole", args, 0))
    assert conflict.value.code == "instruction.version_conflict"
    assert conflict.value.details == {"object_id": "coding", "expected_version": 0, "current_version": 2}
    assert isa.update_backend_role(invoke("UpdateBackendRole", args, None))["role"]["version"] == 3


def test_only_model_api_instructions_compare_model_api_versions(monkeypatch):
    """执行服务只对模型接口指令按模型接口版本比较，同名的执行账号或 Backend 角色不受影响。"""
    from management_portal.execution import isa
    from management_portal.hatg.catalog import instruction_catalog
    from management_portal.hatg.contracts import InstructionCall
    from management_portal.hatg.kernel import Invocation
    catalog = instruction_catalog()
    monkeypatch.setattr(isa.model_api_store, "api_version", lambda api_id: 5 if api_id == "shared_name" else None)
    def invoke(name, arguments):
        return Invocation(catalog[name], InstructionCall(name, arguments, expected_version=1),
                          SimpleNamespace(caller="alice"), "test-version-scope")
    assert isa.version_of(invoke("UpdateModelApi", {"api_id": "shared_name", "changes": {}}), "shared_name") == 5
    assert isa.version_of(invoke("UpdateProviderAccountRegistration",
                                 {"account_id": "shared_name", "changes": {}}), "shared_name") is None
    assert isa.version_of(invoke("UpdateBackendRole",
                                 {"backend_role": "shared_name", "account_id": "codex_test"}), "shared_name") is None


def test_reenable_starts_registered_codex_instance(tmp_path, monkeypatch):
    """恢复登记时启动该账号的模板实例。"""
    from management_portal.execution.accounts import registrations as store, hosting as host; from management_portal.execution import isa
    store.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "codex_one")}, "account_id": "codex_one", "provider": "codex", "kind": "subscription_login",
                               "route_id": "one", "enabled": False}, "alice")
    started = []
    monkeypatch.setattr(host, "start_codex_instance", started.append)
    monkeypatch.setattr(isa, "_registration_public", lambda row, actor: row)
    args = {"account_id": "codex_one", "changes": {"enabled": True}}
    result = isa.update_provider_account_registration(SimpleNamespace(caller="alice", argument=args.get,
                                                                      expected_version_for=lambda account_id: 1))
    assert result["registration"]["enabled"]
    assert started == ["codex_one"]


def test_backend_priority_versioned_and_preserved_when_omitted(tmp_path):
    from management_portal.execution.accounts import registrations as store
    store.create_registration({"account_id": "ordered", "provider": "codex", "kind": "subscription_login",
                               "route_id": "ordered", "config": {"account_dir": str(tmp_path / "ordered")}}, "alice")
    order = ["claude:subscription_login", "codex:subscription_login"]
    role = store.update_role("coding", "ordered", "m", "", 0, "alice", backend_priority=order)
    assert role["backend_priority"] == order
    assert store.update_role("coding", "ordered", "m", "", 1, "alice")["backend_priority"] == order
    with pytest.raises(InstructionError):
        store.update_role("coding", "ordered", "m", "", 1, "alice", backend_priority=list(reversed(order)))
    with pytest.raises(ValueError):
        store.update_role("coding", "ordered", "m", "", 2, "alice", backend_priority=order * 2)
    assert store.update_role("coding", "ordered", "m", "", 2, "alice", backend_priority=[])["backend_priority"] == []
