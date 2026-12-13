"""
:module: lineage.team
:aspects: behavior, architecture-conformance
"""
import threading
from types import SimpleNamespace

import pytest

from management_portal.web import user_preferences
from management_portal.resources import principal_favorites
from management_portal.resources.errors import ResourceServiceUnavailable
from management_common.postgres.database import PostgresConnection
from management_common.state import deletions
from management_portal.identity import presentation_store
from management_portal.web import http_agent_workbench, native_view_isa, web_isa, web_resources
from management_portal.resources import project_registry, resource_favorites
from management_portal.resources.registry_store import get_registry_store
from tests.support.resource_error_contract_test_support import resource_connection


def test_project_favorites_persist_separately_from_lineage_and_do_not_grant_access():
    """验证 Project 收藏仅保存导航偏好，并正确显示权限。

    :importance: P1
    :design: decision_3e07c6d35cac, decision_8fe87d812a4c
    """
    project = "project:AI员工"
    lineage = "lineage:lineage_112233445566"
    assert user_preferences._set_lineage_favorite("CASE-A", project, True)["favorites"] == [project]
    user_preferences._set_lineage_favorite("CASE-A", lineage, True)
    assert user_preferences._lineage_favorite_payload("CASE-A")["favorites"] == [project, lineage]
    assert user_preferences._lineage_favorite_payload("other")["favorites"] == []
    # Removing a bookmark requires only its address, including after access loss.
    assert user_preferences._set_lineage_favorite("CASE-A", project, False)["favorites"] == [lineage]
    with pytest.raises(ValueError):
        user_preferences._set_lineage_favorite("CASE-A", "project:", True)
    with pytest.raises(ValueError):
        user_preferences._set_lineage_favorite("CASE-A", "project:unsafe\nname", True)


def mark_deleted(*targets):
    from management_portal.resources.directory.deletion_receipts import record_removal

    with deletions.operation("SocietyService", "fixture-retirement"):
        with get_registry_store().database.transaction() as connection:
            for key in targets:
                kind, identifier = key.split(":", 1)
                record_removal(connection, kind, identifier, actor="alice")


def stored():
    with presentation_store.database().read() as connection:
        return list(connection.execute(
            "SELECT actor,target_id FROM favorites WHERE surface='lineage' ORDER BY actor,position"
        ).fetchall())


def test_a_deleted_lineage_leaves_my_favorite(monkeypatch):
    """Deletion hides targets before the Web cleanup runs. A failed cleanup remains retryable."""
    from management_common.tasks import store
    from management_common.tasks.kinds import cleanup_kind
    from management_common.state.derived import Reference

    deleted = ["lineage:lineage_aabbccddeeff", "project:Old"]
    for actor in ("alice", "bob"):
        for key in [*deleted, "project:Kept"]:
            user_preferences._set_lineage_favorite(actor, key, True)
    mark_deleted(*deleted)
    before = stored()
    assert len(before) == 6
    monkeypatch.setattr(principal_favorites, "get_resource_service", lambda: pytest.fail("Unexpected RPC"))
    for actor in ("alice", "bob"):
        assert web_isa._navigation_items(actor) == ["Kept"]
        assert resource_favorites.addresses(actor) == []
        for key in deleted:
            with pytest.raises(KeyError):
                user_preferences._set_lineage_favorite(actor, key, True)
    assert stored() == before
    with get_registry_store().database.read_current() as connection:
        job = store.read_task(connection, cleanup_kind("SocietyService"), "fixture-retirement")
    payload = job["payload"]
    assert payload["routes"]["presentation:*"] == "Web"
    handler = deletions.cleanup_routes()["presentation:*"].handler
    mutate = Reference.mutate

    def interrupted(self, *args, **kwargs):
        result = mutate(self, *args, **kwargs)
        if self.table == "portal_ui.favorites" and self.kind == "project":
            raise RuntimeError("interrupted")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Reference, "mutate", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            handler(payload["objects"], job["task_id"])
    assert stored() == before
    for _ in range(2):
        handler(payload["objects"], job["task_id"])
        assert [(r[0], r[1]) for r in stored()] == [("alice", "project:Kept"), ("bob", "project:Kept")]


def test_user_navigation_drops_a_deleted_favorite():
    """Explicit maintenance drains legacy rows, retaining missing bookmarks."""
    keys = ["lineage:lineage_aabbccddeeff", "project:Old", "project:Missing"]
    for key in keys:
        user_preferences._set_lineage_favorite("alice", key, True)
    mark_deleted(*keys[:2])
    assert web_isa._navigation_items("alice") == ["Missing"]
    assert len(stored()) == 3
    assert [presentation_store.repair_deleted_navigation_favorites(limit=1) for _ in range(3)] == [1, 1, 0]
    assert stored()[0][1] == "project:Missing"


def test_favorite_status_uses_authorized_deletion_records_and_distinguishes_access_from_existence(
    resource_connection, monkeypatch,
):
    from management_portal import permission_system

    service, client = resource_connection
    monkeypatch.setattr(principal_favorites, "get_resource_service", lambda: client)
    service._index().internal_candidates.return_value = []
    monkeypatch.setattr(permission_system, "readable_ids", lambda *args, **kw: set(args[2]) - {"Hidden"})
    monkeypatch.setattr(permission_system, "permitted_ids", lambda actor, i, p, ids: set(ids) - {"Denied"})
    missing = "lineage:lineage_000000000001"
    targets = ["project:Hidden", "project:Denied", "project:Unknown", missing]
    result = principal_favorites.project_favorite_statuses("alice", {"favorites": targets})
    assert result["favorite_statuses"] == {
        targets[0]: {"status": "denied"}, targets[1]: {"status": "denied"},
        targets[2]: {"status": "missing"}, missing: {"status": "missing"},
    }
    monkeypatch.setattr(project_registry, "registered_project_ids", lambda _: (_ for _ in ()).throw(RuntimeError()))
    result = principal_favorites.project_favorite_statuses("alice", {"favorites": targets})
    assert result["favorite_statuses"]["project:Unknown"] == {"status": "unavailable"}
    assert result["favorite_statuses"][missing] == {"status": "missing"}


def test_favorites_batch_current_policy_and_keep_bookmarks_when_policy_unavailable(monkeypatch):
    from management_portal import permission_system
    favorites = [f"project:Project{i}" for i in range(201)]
    calls = []

    def offline(*args, **kwargs):
        raise RuntimeError("offline")

    def partial(chunk, *, actor):
        calls.append(len(chunk))
        if len(calls) == 2:
            raise ResourceServiceUnavailable("offline")
        return {"items": {key: {"status": "missing"} for key in chunk}}

    monkeypatch.setattr(principal_favorites, "get_resource_service", lambda: SimpleNamespace(principal_favorites=partial))
    with monkeypatch.context() as patch:
        patch.setattr(permission_system, "readable_ids", offline)
        result = principal_favorites.project_favorite_statuses("alice", {"favorites": favorites})
        assert result["favorite_statuses"] == {key: {"status": "unavailable"} for key in favorites}
        assert not calls
    result = principal_favorites.project_favorite_statuses("alice", {"favorites": favorites})
    assert calls == [100, 100, 1]
    assert result["favorites"] == favorites
    assert [result["favorite_statuses"][key]["status"] for key in favorites] == (
        ["missing"] * 100 + ["unavailable"] * 100 + ["missing"]
    )


def capture_request_sql(service, monkeypatch):
    """Only the Web caller and its socket handler. Startup runs on another thread."""
    sql = []
    execute = PostgresConnection.execute
    active = threading.local()
    active.collect = True

    def scoped(method):
        def invoke(*args, **kwargs):
            active.collect = True
            try:
                return method(*args, **kwargs)
            finally:
                active.collect = False
        return invoke

    def count_sql(self, statement, *args, **kwargs):
        if getattr(active, "collect", False):
            sql.append(" ".join(statement.split()))
        return execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(service, "principal_favorites", scoped(service.principal_favorites))
    monkeypatch.setattr(service, "references", scoped(service.references))
    monkeypatch.setattr(PostgresConnection, "execute", count_sql)
    return sql


def test_signed_batch_query_cost_and_recovery(resource_connection, monkeypatch):
    """Real Web, signed Resource socket, descriptor and preference SQL under test policy."""
    service, client = resource_connection
    monkeypatch.setattr(principal_favorites, "get_resource_service", lambda: client)
    monkeypatch.setattr(service, "resolve", lambda *_a, **_k: pytest.fail("per-item resolve"))
    exchange = client._exchange
    rpc = []

    def count_rpc(method, *args, **kwargs):
        rpc.append(method)
        return exchange(method, *args, **kwargs)

    identifiers = [f"lineage_{i:012x}" for i in range(101)]
    with get_registry_store().writer("lineage") as writer:
        for rid in identifiers:
            writer.put("lineage", rid, {"resource_id": rid, "title": "Title " + rid,
                                         "attributes": {"leader_resident_id": "resident_112233445566"}})
    sql = capture_request_sql(service, monkeypatch)
    monkeypatch.setattr(client, "_exchange", count_rpc)
    monkeypatch.setattr(web_resources, "get_resource_service", lambda: client)
    counts, generic_counts = [], []
    for size in (0, 1, 24, 101):
        with presentation_store.database().transaction() as connection:
            for rid in identifiers[:size]:
                presentation_store.write_favorite(connection, "alice", "lineage", "lineage:" + rid, True)
        rpc.clear()
        sql.clear()
        result = native_view_isa.favorite_statuses(SimpleNamespace(caller="alice"))
        assert result["favorites"] == ["lineage:" + rid for rid in identifiers[:size]]
        for rid in identifiers[:size]:
            assert result["favorite_statuses"]["lineage:" + rid] == {
                "status": "available", "title": "Title " + rid, "leader_resident_id": "resident_112233445566",
            }
        assert rpc == ["resource.principal_favorites"] * ((size + 99) // 100)
        assert all(statement.startswith(("SELECT", "SET")) for statement in sql), sql
        counts.append(len(sql))
        rpc.clear()
        sql.clear()
        assert web_isa._navigation_items("alice") == identifiers[:size]
        assert not rpc and len(sql) == 2, sql
        sql.clear()
        generic = native_view_isa.HANDLERS["ListResourceFavorites"](SimpleNamespace(caller="alice"))
        assert [item["address"] for item in generic["items"]] == identifiers[:size]
        assert all(item["status"] == "available" for item in generic["items"]), generic["items"][:1]
        assert rpc == ["resource.references"] * ((size + 99) // 100)
        assert all(statement.startswith(("SELECT", "SET")) for statement in sql), sql
        generic_counts.append(len(sql))
    assert counts == [1, 5, 5, 8], counts
    assert generic_counts == [1, 4, 4, 7], generic_counts
    mark_deleted(*["lineage:" + rid for rid in identifiers])
    sql.clear()
    rpc.clear()
    assert native_view_isa.favorite_statuses(SimpleNamespace(caller="alice")) == {
        "favorites": [], "favorite_statuses": {},
    }
    assert not rpc and len(sql) == 1 and sql[0].startswith("SELECT")
    assert len(stored()) == len(identifiers)


def test_project_and_private_lineage_http_batch(resource_connection, monkeypatch):
    """HTTP only exposes currently readable labels. Private AMA titles never leave the owner."""
    service, client = resource_connection
    monkeypatch.setattr(principal_favorites, "get_resource_service", lambda: client)
    monkeypatch.setattr(http_agent_workbench.http_responses, "_serve_json", lambda _, status, body: (status, body))
    with get_registry_store().writer(project_registry.COLLECTION) as writer:
        writer.put(project_registry.COLLECTION, project_registry.DOCUMENT_ID, {
            "projects": [{"id": name, "directory": {"owner_id": name}} for name in ("Other", "AI员工")]
        })
    rid = "lineage_aabbccddeeff"
    with get_registry_store().writer("lineage") as writer:
        writer.put("lineage", rid, {"resource_id": rid, "title": "Private",
                                    "attributes": {"lineage_membership": "personal", "created_by": "bob"}})
    targets = ["project:AI员工", "lineage:" + rid, "project:Missing"]
    for actor in ("alice", "bob"):
        for key in targets:
            user_preferences._set_lineage_favorite(actor, key, True)
    handler = http_agent_workbench.AgentWorkbenchHttp()
    status, payload = handler.get_favorites(None, None, "alice")
    assert status == 200
    assert payload["favorites"] == targets
    assert payload["favorite_statuses"] == {
        "project:AI员工": {"status": "available", "title": "AI员工", "leader_resident_id": ""},
        "lineage:" + rid: {"status": "missing"},
        "project:Missing": {"status": "missing"},
    }
    _, own = handler.get_favorites(None, None, "bob")
    assert own["favorite_statuses"]["lineage:" + rid]["title"] == "Private"
    with pytest.raises(ValueError, match="100"):
        client.principal_favorites(targets * 34, actor="alice")


def test_index_candidates_require_readiness_and_exact_kind(resource_connection, monkeypatch):
    """An index outage only affects legacy targets. Mixed identities cannot leak titles."""
    from management_portal.resources.index_runtime import ResourceIndexRuntime

    service, client = resource_connection
    first, second, missing = (f"lineage_{i:012x}" for i in range(3))
    records = {first: {"resource_id": first, "resource_type": "lineage", "title": "Legacy"},
               second: {"resource_id": second, "resource_type": "resident", "title": "Wrong type"}}
    index = ResourceIndexRuntime(
        store=SimpleNamespace(internal_get=records.__getitem__, adapter_has_snapshot=lambda name: True),
        adapters=(), adapter_layer_factory=lambda *_a, **_kw: SimpleNamespace(
            adapters={"society": SimpleNamespace(resource_types=["lineage"])}),
    )
    monkeypatch.setattr(service, "_index_provider", index)
    keys = ["lineage:" + rid for rid in (first, second, missing)]
    rows = client.principal_favorites(keys, actor="alice")["items"]
    assert rows[keys[0]] == {"status": "available", "title": "Legacy", "leader_resident_id": ""}
    assert rows[keys[1]] == rows[keys[2]] == {"status": "missing"}
    index.store.adapter_has_snapshot = lambda _: False
    assert client.principal_favorites(keys, actor="alice")["items"] == {k: {"status": "unavailable"} for k in keys}


def test_concurrent_delete_prevents_a_late_favorite(monkeypatch):
    """A writer that reaches deletion's lock before commit must observe the marker after it waits."""
    from concurrent.futures import ThreadPoolExecutor

    reached = threading.Event()
    lock = deletions.lock_identity

    def observe_lock(connection, identifier):
        reached.set()
        lock(connection, identifier)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with get_registry_store().database.transaction() as connection:
            deletions.record(connection, "project", "Race", cause="race", deleted_by="alice")
            monkeypatch.setattr(deletions, "lock_identity", observe_lock)
            write = executor.submit(user_preferences._set_lineage_favorite, "alice", "project:Race", True)
            assert reached.wait(3)
        with pytest.raises(KeyError):
            write.result(timeout=3)
    assert not stored()


def test_project_query_cost_and_navigation_command(resource_connection, monkeypatch):
    """Project names are looked up in the registry in bulk. A command returns its existing snapshot."""
    service, client = resource_connection
    monkeypatch.setattr(principal_favorites, "get_resource_service", lambda: client)
    monkeypatch.setattr(web_isa, "_named_user", lambda _inv: "alice")
    identifiers = [f"Example{i}" for i in range(101)]
    with get_registry_store().writer(project_registry.COLLECTION) as writer:
        writer.put(project_registry.COLLECTION, project_registry.DOCUMENT_ID, {
            "projects": [{"id": name, "directory": {"owner_id": name}} for name in identifiers]
        })
    sql = capture_request_sql(service, monkeypatch)
    for size, expected_sql in [(1, 4), (24, 4), (101, 6)]:
        with presentation_store.database().transaction() as connection:
            for rid in identifiers[:size]:
                presentation_store.write_favorite(connection, "alice", "lineage", "project:" + rid, True)
        sql.clear()
        result = native_view_isa.favorite_statuses(SimpleNamespace(caller="alice"))
        assert result["favorite_statuses"] == {
            "project:" + rid: {"title": rid, "status": "available", "leader_resident_id": ""}
            for rid in identifiers[:size]
        }
        assert len(sql) == expected_sql and all(s.startswith("SELECT") for s in sql), sql
    sql.clear()
    result = web_isa.set_user_navigation_favorite(SimpleNamespace(
        argument={"object_id": identifiers[0], "favorite": False}.get,
    ))
    assert result["items"] == identifiers[1:]
    assert sum(s.startswith("SELECT target_id FROM favorites") for s in sql) == 2
    assert sum(s.startswith("DELETE") for s in sql) == 1
