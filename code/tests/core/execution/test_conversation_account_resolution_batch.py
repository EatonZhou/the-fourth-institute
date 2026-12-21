"""Account directory reads through the real local service and isolated PG.

:module: platform.core
"""
from __future__ import annotations

from tests.support.conversation_account_resolution_batch_test_support import ACTOR, catalog, populate
import json
import time
from threading import get_ident

import pytest

from management_portal.execution.providers import model_api_store
from management_portal.execution.accounts import accounts, registrations as account_registrations
from management_portal.society_service.resident import catalog as resident_catalog
from management_portal.society_service.server import LocalSocietyService








def count_reads(monkeypatch):
    # LocalSocietyService resolves the page synchronously. Execution maintenance
    # independently reads the same model catalog on its background thread.
    request_thread = get_ident()
    counts = {"builds": 0, "model_api_reads": 0}
    build, read = accounts.default_execution_accounts, model_api_store.apis
    def counted_build(**kwargs):
        if get_ident() == request_thread:
            counts["builds"] += 1
        return build(**kwargs)
    def counted_read():
        if get_ident() == request_thread:
            counts["model_api_reads"] += 1
        return read()
    monkeypatch.setattr(accounts, "default_execution_accounts", counted_build)
    monkeypatch.setattr(model_api_store, "apis", counted_read)
    return counts


def activity(**options):
    return LocalSocietyService().resident.list_resident_conversation_activity(ACTOR, **options)


@pytest.mark.parametrize("count", [4, 50])
def test_real_service_builds_once_for_mixed_routes(catalog, monkeypatch, count):
    """混合路由会话请求仅构建一次账号目录"""
    routes = [("codex", ""), ("codex", "two"), ("claude", ""),
              ("claude", "batch_deepseek"), ("provider_api", "batch_api"),
              ("provider_api", "batch_missing"), ("provider_api", "batch_disabled")]
    # Empty native routes select available subscriptions. Explicit API routes
    # keep their identity, including disabled registrations.
    expected = ["codex_one", "codex_two", "batch_native", "batch_deepseek", "batch_api", "other", "batch_disabled"]
    ids = populate(count, routes=routes)
    counts = count_reads(monkeypatch)
    start = time.perf_counter()
    result = activity(page_size=50)
    elapsed = (time.perf_counter() - start) * 1000
    assert [(r["resident_id"], r["account_id"]) for r in result["residents"]] == [
        (rid, expected[index % len(expected)]) for index, rid in enumerate(ids)]
    print(json.dumps({"scope": "isolated-PG LocalSocietyService", "count": count,
                      "elapsed_ms": elapsed, **counts}))
    assert counts == {"builds": 1, "model_api_reads": 1}


def test_one_request_shares_accounts_across_authorized_candidate_pages(catalog, monkeypatch):
    """同次请求跨候选分页共享账号且过滤不可见会话"""
    ids = populate(6, hidden={1, 3, 5}, routes=[("codex", "one")])
    counts = count_reads(monkeypatch)
    first = activity(page_size=2)
    assert [r["resident_id"] for r in first["residents"]] == [ids[0], ids[2]]
    assert first["next_page_token"]
    assert counts == {"builds": 1, "model_api_reads": 1}
    second = activity(page_size=2, page_token=first["next_page_token"])
    assert [r["resident_id"] for r in second["residents"]] == [ids[4]]
    assert not second["next_page_token"]
    assert counts == {"builds": 2, "model_api_reads": 1}
    assert activity(resident_ids=[ids[1], ids[3], ids[5]])["residents"] == []
    assert counts["builds"] == 2
    # Engagement is actor scoped as well as subject to Lineage visibility.
    owner = LocalSocietyService().resident.list_resident_conversation_activity(
        "account-batch-other", resident_ids=ids)
    assert owner["residents"] == []  # no engagement by this actor


def test_next_request_refreshes_automatic_candidates_and_disabled_configuration(catalog, monkeypatch):
    """后续请求重新选择可用账号并刷新禁用状态"""
    ids = populate(2, routes=[("codex", "one"), ("provider_api", "batch_api")])
    from management_portal.execution.accounts import selection as account_selection
    store = resident_catalog.get_catalog().state_store
    record = store.resident_record(ids[0])
    record["execution_settings"] = {**(record.get("execution_settings") or {}), "account_selection": "auto"}
    store.put_resident_record(ids[0], record, commit_configuration=True)
    samples = [{"account_id": "codex_" + route, "provider": "codex", "kind": "subscription_login",
                "backend_route_id": route, "enabled": True} for route in ("one", "two")]
    monkeypatch.setattr(account_selection, "observations", lambda: samples)
    counts = count_reads(monkeypatch)
    first = activity(resident_ids=ids)["residents"]
    assert [r["account_id"] for r in first] == ["codex_one", "batch_api"]
    account_registrations.update_registration("codex_one", {"enabled": False}, 1, ACTOR)
    model_api_store.update_api("batch_api", {"enabled": False}, ACTOR)
    second = activity(resident_ids=ids)["residents"]
    assert [r["account_id"] for r in second] == ["codex_two", "batch_api"]
    assert counts == {"builds": 2, "model_api_reads": 2}


def test_bad_route_preserves_error_and_does_not_leave_cached_configuration(tmp_path, catalog, monkeypatch):
    """无效账号路由报错且修复后下次请求重新读取配置"""
    ids = populate(1, routes=[("claude", "batch_missing")])
    counts = count_reads(monkeypatch)
    with pytest.raises(ValueError, match="unknown Execution account route"):
        activity(resident_ids=ids)
    account_registrations.create_registration({"config": {"account_dir": str(tmp_path / "accounts" / "batch_missing")}, "account_id": "batch_missing", "kind": "subscription_login",
                                               "provider": "claude", "route_id": "batch_missing"}, ACTOR)
    assert activity(resident_ids=ids)["residents"][0]["account_id"] == "batch_missing"
    assert counts == {"builds": 2, "model_api_reads": 2}


def test_empty_and_invalid_requests_do_not_build_accounts(catalog, monkeypatch):
    """空会话与无效分页请求不构建账号目录"""
    counts = count_reads(monkeypatch)
    assert activity(page_size=2)["residents"] == []
    assert activity(resident_ids=[])["residents"] == []
    for options in ({"page_size": 0}, {"page_size": 101},
                    {"page_size": 2, "resident_ids": []},
                    {"page_size": 2, "page_token": "invalid"}):
        with pytest.raises(ValueError):
            activity(**options)
    assert counts == {"builds": 0, "model_api_reads": 0}
