"""Regression evidence for ISA audit G6's organization and deletion rules.

:module: spec.design-governance
"""
from tests.support import lineage_graph_changes as graph_changes
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

from management_portal.hatg.contracts import InstructionError
from management_portal.society_service.lineage import graph_edits as lineage_graph_edits, lifecycle as lineage_lifecycle, moves as lineage_moves, reads as lineage_reads, resident_nodes as lineage_resident_nodes, state as lineage_state; from management_portal.society_service import principal_hierarchy_domain, project_domain, resource_client; from management_portal.society_service.resident import catalog as resident_catalog, registration_domain as resident_registration_domain
from tests.support.isa_test_support import ACTOR, ok, reset_kernels
from tests.support.hatg_move_resident_test_support import teams, request, execute, graph  # noqa: F401
from tests.support.principal_hierarchy_test_support import family, make_project_graph
from tests.support.project_deletion_test_support import _configure_project
from tests.support.resident_creation_test_support import future_creation_store, _new_session_payload


@pytest.mark.parametrize("failure", [RuntimeError("termination unconfirmed"), PermissionError("deletion denied")])
def test_project_deletion_prepares_all_lineages_before_unregistering(monkeypatch, tmp_path, failure):
    """任一 Lineage 的删除准备失败时，Project 尚未注销，也没有部分删除进度。"""
    first, second = "lineage_aaaaaaaaaaaa", "lineage_bbbbbbbbbbbb"
    root, _, _, deleted = _configure_project(monkeypatch, tmp_path, lineages=([first, second], []))
    original = lineage_lifecycle.prepare_lineage_deletion
    prepared = []

    @contextmanager
    def prepare(identifier, actor):
        prepared.append(identifier)
        if identifier == second:
            raise failure
        with original(identifier, actor) as commit:
            yield commit

    monkeypatch.setattr(lineage_lifecycle, "prepare_lineage_deletion", prepare)
    with pytest.raises(InstructionError) as error:
        project_domain.delete_project("Example", "alice")
    assert error.value.code == "instruction.failed"
    assert error.value.commit_state == "not_committed"
    assert error.value.details["deleted_lineage_ids"] == []
    assert error.value.details["deleted_resident_ids"] == []
    assert prepared == [first, second]
    assert deleted == [] and root.exists()
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_portal.resources.registry_store import get_registry_store
    assert get_directory_cleanup_store().status(owner_id="Example") == []
    from management_common.state import deletions
    with get_registry_store().database.read() as conn:
        assert deletions.get(conn, "project", "Example") is None
    assert project_domain.project_registry.load()["projects"][0]["id"] == "Example"


def test_ensure_project_principal_serializes_concurrent_creation(future_creation_store, monkeypatch):
    """并发确保 Project 主 Resident 时只创建一个，且它以自有 Workspace 为默认工作目录"""

    project_id = "ConcurrentPrincipal"
    records, calls = [], []
    started = Barrier(2)
    concurrent_registration = Event()
    original_register = resident_registration_domain.register_resident_and_lineage
    project_root = future_creation_store.parent / project_id
    project_root.mkdir()
    original_project_root = lineage_state.resource_port.project_root
    monkeypatch.setattr(lineage_state.resource_port, "project_root", lambda identifier, *, actor:
                        project_root if identifier == project_id else original_project_root(identifier, actor=actor))
    monkeypatch.setattr(resource_client, "_query_all", lambda *args, **kwargs: [
        {"resource_id": project_id, "attributes": {"path": str(project_root)}},
    ])

    def register(payload, actor, **kwargs):
        selected = payload.get("project_id") == project_id and kwargs.get("project_principal")
        if selected:
            calls.append(payload)
            if len(calls) > 1:
                concurrent_registration.set()
            concurrent_registration.wait(0.2)
        record, item = original_register(payload, actor, **kwargs)
        if selected:
            records.append(item)
        return record, item

    monkeypatch.setattr(resident_registration_domain, "register_resident_and_lineage", register)

    def ensure():
        started.wait()
        return principal_hierarchy_domain.ensure_project(project_id, ACTOR)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: ensure(), range(2)))
    assert results[0]["resident_id"] == results[1]["resident_id"]
    assert len(records) == len(calls) == 1
    assert sorted(item["created"] for item in results) == [False, True]
    canonical = resident_catalog.get_catalog().get(results[0]["resident_id"])
    assert canonical["project_id"] == project_id
    assert canonical["lineage_id"] == results[0]["lineage_id"]
    # The principal owns its node Workspace, which is its default cwd.
    assert canonical["owned_workspace"]["workspace_id"] == canonical["owned_workspace_id"]
    assert resident_catalog.default_cwd_path(canonical) == canonical["owned_workspace"]["path"]


def test_allow_empty_source_is_permission_for_an_ordinary_member(teams):
    """迁移普通成员时传 allow_empty_source 也能成功，源 Leader 不变"""
    call = request(teams)
    call["arguments"]["allow_empty_source"] = True
    result = execute(call)
    assert result.status == "committed", result.error
    assert graph(teams[0])["leader_resident_id"] == teams[0]["resident_id"]


@pytest.mark.parametrize("project_id", ["", "project_test"])
def test_personal_lineage_auto_move_preserves_membership(future_creation_store, project_id):
    """从个人 Lineage 迁出对象时自动新建的 Lineage 保持个人归属和原 Project"""
    reset_kernels()
    source = lineage_lifecycle.create_lineage({"title": "Personal", "lineage_membership": "personal", "project_id": project_id}, ACTOR)
    source = graph_changes.create_component(source["lineage_id"], {
        "kind": "event_source", "config": {"event_type": "manual.triggered"},
        "expected_revision": source["revision"],
    }, ACTOR)["lineage"]
    component = source["program"]["components"][0]["id"]
    moved = ok("MoveLineageObjects", {"lineage_id": source["lineage_id"], "object_ids": [component]})
    target = lineage_reads.get_lineage(moved["target_lineage_id"], ACTOR)
    assert target["lineage_membership"] == "personal"
    assert target["project_id"] == project_id
    assert target["title"] == "Personal · 迁出"
    assert target["program"]["components"][0]["id"] == component


def project_with_child():
    project, child = family("Project"), family("Child")
    make_project_graph(project["lineage_id"])
    return project, child




@pytest.mark.parametrize("action", ["move", "delete"])
def test_project_leader_transition_chooses_own_member(future_creation_store, monkeypatch, action):
    """迁走或删除 Project 层 Leader 时从本 Lineage 自己的成员中选新 Leader"""
    from management_portal.society_service.lineage import subgraph as lineage_subgraph

    project = family("Project")
    remaining = lineage_resident_nodes.create_lineage_resident(project["lineage_id"], _new_session_payload("Own successor"), ACTOR)["resident"]
    family("Child")
    make_project_graph(project["lineage_id"])
    target = family("Target")
    # A deterministic adversarial choice makes reference candidates fail every time.
    monkeypatch.setattr(lineage_subgraph.secrets, "choice", lambda candidates: candidates[-1])
    if action == "move":
        result = lineage_moves.move_lineage_subgraph(project["lineage_id"], {
            "object_ids": [project["resident_id"]], "target_lineage_id": target["lineage_id"],
        }, ACTOR)
        assert result["resident_ids"] == [project["resident_id"]]
    else:
        lineage_graph_edits.delete_lineage_graph_objects(project["lineage_id"], {"resident_ids": [project["resident_id"]]}, ACTOR)
    assert lineage_reads.get_lineage(project["lineage_id"], ACTOR)["leader_resident_id"] == remaining["resident_id"]


def test_project_leader_move_without_own_successor_rolls_back(future_creation_store):
    """Project 层 Leader 没有本 Lineage 的接任者时迁移失败并回滚"""
    from management_portal.society_service.resident import catalog as resident_catalog

    project, _ = project_with_child()
    target = family("Target")
    original = lineage_reads.get_lineage(project["lineage_id"], ACTOR)
    with pytest.raises(ValueError, match="Project leader"):
        lineage_moves.move_lineage_subgraph(project["lineage_id"], {
            "object_ids": [project["resident_id"]], "target_lineage_id": target["lineage_id"],
        }, ACTOR)
    assert resident_catalog.get_catalog().get(project["resident_id"])["lineage_id"] == project["lineage_id"]
    assert lineage_reads.get_lineage(project["lineage_id"], ACTOR) == original


def test_the_only_resident_of_a_project_lineage_is_its_leader_and_stays(future_creation_store):
    """Project 层 Lineage 唯一的 Resident 是 Leader，不能被删除"""
    project, _ = project_with_child()
    original = lineage_reads.get_lineage(project["lineage_id"], ACTOR)
    assert original["leader_resident_id"] == project["resident_id"]
    with pytest.raises(ValueError, match="Project 层 Lineage 必须有 Leader"):
        lineage_graph_edits.delete_lineage_graph_objects(project["lineage_id"], {"resident_ids": [project["resident_id"]]}, ACTOR)
    assert lineage_reads.get_lineage(project["lineage_id"], ACTOR) == original






def test_deleted_duty_instructions_are_not_in_the_catalog():
    """已删除的 Duty 指令不在 ISA 目录中"""
    from management_portal.hatg.catalog import instruction_catalog
    assert not {"GetDutyBindings", "UpdateDutyBindings", "ResolveDuty"} & set(instruction_catalog())
