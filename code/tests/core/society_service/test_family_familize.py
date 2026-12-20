"""Familize and Unfamilize through the ISA (decision_44cf587c1721, decision_5b5653c3eaa5).

:module: lineage.hatg
"""

from __future__ import annotations

from tests.support.family_familize_test_support import charters
import math

import pytest
from tests.support.family_test_support import create_graph_object
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401 - fixture

from management_portal.society_service.family import facade as family_facade; from management_portal.society_service.resident import intake_domain as resident_intake_domain
from management_portal.society_service.resident.record_domain import find_resident as _find_resident
from tests.support.isa_test_support import ACTOR, ok, run
from tests.support.lineage_lifecycle_test_support import graph, lineage, resident


def test_member_can_create_team_after_correcting_project_wide_resident_denial(lineage, charters, monkeypatch):
    from tests.support.permission_test_support import Fact, enable

    leader, member = (resident(lineage, title) for title in ("Leader", "Member"))
    ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": leader}})
    world = enable(monkeypatch)
    world.place(Fact("project", "project_test"), Fact("lineage", lineage, {"project": "project_test"}),
                Fact("resident", leader, {"lineage": lineage}), Fact("resident", member, {"lineage": lineage}))
    block = world.deny("@residents", "project_test", "@actions")
    assert not world.holds(member, "@admin", lineage)
    with world.store.transaction() as connection:
        world.store.update(connection, block.entry_id, expected_version=1, effect=block.effect,
                           p=block.p, a=block.a, r=block.r, disabled=True)
    assert ok("GetLineage", {"lineage_id": lineage}, actor=member)["lineage"]
    child = ok("CreateResident", {"lineage_id": lineage, "title": "Designer", "provider": "codex"},
               actor=member, key="member-child")["resident_id"]
    team = ok("Familize", {"lineage_id": lineage, "resident_ids": [member, child]}, actor=member, key="member-team")
    assert team["family_id"]


def _wire(lineage_id: str, target: str, key: str, *, shared_with: str) -> str:
    source = create_graph_object(lineage_id, 'component', {'kind': 'event_source', 'title': 'Start', 'config': {'event_type': 'manual.triggered'}}, key=f'{key}-source')
    # A shared source remains outside the Family and exercises its public entry.
    create_graph_object(lineage_id, 'wire', {'kind': 'route', 'source': source, 'target': shared_with}, key=f'{key}-shared')
    return create_graph_object(lineage_id, 'wire', {'kind': 'route', 'source': source, 'target': target}, key=key)


def _target_of(lineage_id: str, wire_id: str) -> str:
    return next(item for item in graph(lineage_id)["program"]["wires"] if item["id"] == wire_id)["target"]


@pytest.mark.parametrize("via_template", [False, True], ids=["instruction", "template"])
@pytest.mark.parametrize("count", [1, 2])
def test_familize_existing_members_replaces_parent_roster_atomically(lineage, charters, via_template, count):
    """已有 Family 内成员可原地组合成子 Family，解散后还原父组名册。"""
    first, second, sibling = (resident(lineage, title) for title in ("Debug", "Test", "Docs"))
    ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": first}})
    parent = ok("Familize", {"lineage_id": lineage, **({"scope": "lineage"} if via_template else
                 {"resident_ids": [first, second, sibling]})})
    selected = [first, second][:count]
    # Keep display reads pinned while nested registration commits its own acknowledgements.
    from management_portal.society_service.read_snapshot import read_snapshot_scope
    with read_snapshot_scope():
        if via_template:
            template = next(t for t in ok("ListTemplates", {})["templates"] if t.get("builtin_key") == "family")
            child = ok("ApplyTemplate", {"lineage_id": lineage, "template_id": template["template_id"],
                                         "target": {"kind": "resident" if count == 1 else "selection",
                                                    "resident_ids": selected}})
        else:
            child = ok("Familize", {"lineage_id": lineage, "resident_ids": selected})
    view = graph(lineage)
    blocks = {b["id"]: b for b in view["function_blocks"]}
    outer, inner = blocks[parent["function_block_id"]], blocks[child["function_block_id"]]
    assert set(outer["family"]["members"]) == {child["facade_resident_id"], sibling} | ({second} if count == 1 else set())
    assert set(inner["family"]["members"]) == set(selected)
    assert outer["family"]["previous_leader_id"] == child["facade_resident_id"]
    assert view["leader_resident_id"] == parent["facade_resident_id"]
    assert any(e["id"] == child["function_block_id"] for e in outer["elements"])
    assert not set(selected) & {e["id"] for e in outer["elements"]}
    for rid in (first, second, sibling, child["facade_resident_id"]):
        assert sum(rid in b.get("family", {}).get("members", []) for b in blocks.values()) == 1
    watch_ids = {e["id"] for e in outer["elements"] if e["kind"] == "wire"}
    assert not any(w["target"] in selected for w in view["program"]["wires"]
                   if w["id"] in watch_ids and w["kind"] == "watch")
    wrapper = ok("Familize", {"lineage_id": lineage, "resident_ids": [child["facade_resident_id"]]})
    outer = next(b for b in graph(lineage)["function_blocks"] if b["id"] == parent["function_block_id"])
    assert wrapper["facade_resident_id"] in outer["family"]["members"]
    assert child["facade_resident_id"] not in outer["family"]["members"]
    ok("Unfamilize", {"lineage_id": lineage, "family_id": wrapper["family_id"],
                       "rewire_to_resident_id": child["facade_resident_id"]})
    ok("Unfamilize", {"lineage_id": lineage, "family_id": child["family_id"], "rewire_to_resident_id": first})
    outer = next(b for b in graph(lineage)["function_blocks"] if b["id"] == parent["function_block_id"])
    assert set(outer["family"]["members"]) == {first, second, sibling}
    assert outer["family"]["previous_leader_id"] == first


def test_facade_rename_updates_family_title_and_survives_parameter_changes(lineage, charters, monkeypatch):
    """门面改名同步 Family 标题且后续参数更新保留名称"""
    member = resident(lineage, "Member")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [member], "title": "Original"})
    facade = family["facade_resident_id"]
    from management_portal.society_service.lineage import state as lineage_state, read_cache as lineage_read_cache
    monkeypatch.setattr(lineage_state, "_LINEAGE_READ_CACHE",
                        lineage_read_cache.LineageReadCache(ttl_seconds=3600))
    before_graph = graph(lineage)
    before = next(item for item in before_graph["function_blocks"]
                  if item["id"] == family["function_block_id"])
    assert before["title"] == "Original"
    # Another service process cannot invalidate this process's warm read cache.
    with monkeypatch.context() as other_process:
        other_process.setattr(lineage_state, "_LINEAGE_READ_CACHE", lineage_read_cache.LineageReadCache())
        ok("UpdateResident", {"lineage_id": lineage, "resident_id": facade, "title": "Renamed"})
    renamed_graph = graph(lineage)
    assert renamed_graph["revision"] == before_graph["revision"], "identity rename preserves the graph authoring clock"
    assert next(node for node in renamed_graph["nodes"] if node["id"] == facade)["title"] == "Renamed"
    block = next(item for item in renamed_graph["function_blocks"]
                    if item["id"] == family["function_block_id"])
    assert block["title"] == "Renamed"
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"],
                                      "goal": "Updated goal"})
    assert _find_resident(facade)["title"] == "Renamed"
    assert family_facade.chat_presentation(_find_resident(facade))["title"] == "Renamed"
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"],
                                      "title": "Edited in block menu"})
    assert _find_resident(facade)["title"] == "Edited in block menu"
    assert family_facade.chat_presentation(_find_resident(facade))["title"] == "Edited in block menu"


def test_an_untitled_family_is_named_after_a_member_and_a_lineage_family_after_its_lineage(lineage, charters):
    """未指定标题时，选区 Family 以随机成员名称加 -family 命名，整条 Lineage 的 Family 用 Lineage 标题"""
    first, second, third = (resident(lineage, name) for name in ("Auth", "Pages", "Menu"))
    named = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second]})
    template = next(t for t in ok("ListTemplates", {})["templates"] if t.get("builtin_key") == "family")
    applied = ok("ApplyTemplate", {"lineage_id": lineage, "template_id": template["template_id"],
                                   "target": {"kind": "resident", "resident_ids": [third]}})
    blocks = {block["id"]: block["family"] for block in graph(lineage)["function_blocks"] if "family" in block}
    assert blocks[named["function_block_id"]]["title"] in {"Auth-family", "Pages-family"}
    assert _find_resident(named["facade_resident_id"])["title"] == blocks[named["function_block_id"]]["title"]
    assert blocks[applied["function_block_id"]]["title"] == "Menu-family"

    whole = ok("CreateLineage", {"title": "Whole team", "project_id": "project_test"}, key="whole")["lineage_id"]
    resident(whole, "Member")
    family = ok("Familize", {"lineage_id": whole, "scope": "lineage"})
    assert next(block["family"]["title"] for block in graph(whole)["function_blocks"]
                if block["id"] == family["function_block_id"]) == "Whole team"


def test_familize_hands_leadership_and_wires_to_the_facade_and_unfamilize_returns_them(lineage, charters, registered_portal_tools):
    """Familize 把 leader 与外部连线交给门面，Unfamilize 交还

    Familize 创建门面与 steward、转移 leader 与自动运行身份、改接顶层连线，并由门面向 steward 投递章程（info 只写内容，性质由投递方式表达）；周期回顾的结果只写入记忆库，只有需要 owner 决定或处理的事项才通知 owner（章程与周期回顾事件一致）；门面的 Chat 按顺序列出 Family 名称与成员；Unfamilize 原样交还。

    :module: lineage.team
    :design: decision_44cf587c1721, decision_5b5653c3eaa5
    """
    first, second, outsider = (resident(lineage, name) for name in ("Auth", "Pages", "Outsider"))
    ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": first}}, key="leader")
    wire = _wire(lineage, second, "to-pages", shared_with=outsider)

    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second], "title": "Portal Auth",
                             "goal": "维护 Portal 登录"}, key="familize")

    facade, steward, router = family["facade_resident_id"], family["steward_resident_id"], family["router_resident_id"]
    view = graph(lineage)
    assert view["leader_resident_id"] == facade == family["leader_resident_id"]
    # Unconfigured Family roles have no execution account.
    assert not _find_resident(router)["backend_route_id"]
    settings = ok("GetResidentSettings", {"resident_id": router})["settings"]
    assert not settings.get("backend_role")
    assert "family-work-guide.md" in charters[0][1]
    assert family["rewired_wire_ids"] == [wire] and _target_of(lineage, wire) == facade
    assert family_facade.facade_configuration(_find_resident(facade))["previous_leader_id"] == first
    assert family_facade.is_steward(_find_resident(steward))
    assert family_facade.family_member_ids(_find_resident(facade)) == {first, second}
    from management_portal.society_service.family.definition import family_elements
    block = next(item for item in view["function_blocks"] if item["id"] == family["function_block_id"])
    elements = family_elements(view, block)
    owned_ids = {item["id"] for item in elements}
    internal = [item for item in view["program"]["wires"] if item["id"] in owned_ids]
    # Generated structure evolves with summary/recovery duties. Check its
    # endpoints and roles rather than a historical aggregate wire count.
    element_ids = {item["id"] for item in view["nodes"] + view["program"]["components"] + view["program"]["wires"]}
    assert len({item["id"] for item in internal}) == len(internal)
    assert all(item["source"] in element_ids and item["target"] in element_ids for item in internal)
    sources = [item for item in view["program"]["components"]
               if item["id"] in owned_ids and item["kind"] == "event_source"]
    assert [item["config"]["event_type"] for item in sources] == ["resident.message_received"]
    assert {(w["source"], w["target"]) for w in internal if w["kind"] == "watch"} == {(sources[0]["id"], facade)}
    assert charters and charters[0][0] == steward and "Family 已创建" in charters[0][1]
    from management_portal.society_service.family.tasks import guide
    path, _, content = guide(_find_resident(steward))
    assert path in charters[0][1] and "维护 Portal 登录" in content
    assert "GetResidentSummaries" in content and "UpdateResidentSummaryConsolidation" in content
    assert "UpdateFacadeSummary" in content
    assert "不是自动删除指令" in content
    # The facade's Chat names the Family and its members, in their order.
    presentation = family_facade.chat_presentation(_find_resident(facade))
    assert {key: presentation[key] for key in ("family_id", "title", "members")} == {
        "family_id": family["family_id"], "title": "Portal Auth",
        "members": sorted([{"resident_id": first, "title": "Auth"}, {"resident_id": second, "title": "Pages"}], key=lambda item: item["resident_id"]),
    }
    assert presentation["lineage_id"] == lineage
    assert [node["role"] for node in presentation["nodes"]] == ["router", "steward", "member", "member"]
    assert family_facade.chat_presentation(_find_resident(first)) == {}

    refused = run('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': facade}]})
    assert refused.error["code"] == "instruction.conflict"
    again = run("Familize", {"lineage_id": lineage, "resident_ids": [second, outsider]})
    assert again.error["code"] == "instruction.invalid_arguments" and "同一个直属 Family" in again.error["message"]
    direct = run("DeleteFunctionBlock", {"lineage_id": lineage, "function_block_id": family["function_block_id"]})
    assert direct.error["code"] == "instruction.invalid_arguments"
    fork = run("ForkResident", {"lineage_id": lineage, "source_resident_id": facade})
    assert fork.error["code"] == "instruction.conflict"

    # Read through the facade, then explicitly target the Router to save.
    refused = run("UpdateResidentSettings", {"resident_id": facade, "changes": {"model": "gpt-5.6-sol"}})
    assert refused.error["code"] == "instruction.invalid_arguments"
    assert refused.error["details"]["runtime_settings_resident_id"] == router
    facade_settings = ok("GetResidentSettings", {"resident_id": facade})
    assert facade_settings["runtime_settings_resident_id"] == router
    ok("UpdateResidentSettings", {"resident_id": router, "changes": {"model": "gpt-5.6-sol"},
                                  "expected_revision": facade_settings["runtime_settings_revision"]}, key="router-model")
    assert ok("GetResidentSettings", {"resident_id": router})["settings"]["model"] == "gpt-5.6-sol"
    assert ok("GetResidentSettings", {"resident_id": facade})["settings"]["model"] == "gpt-5.6-sol"
    block = next(item for item in graph(lineage)["function_blocks"]
                    if item["id"] == family["function_block_id"])
    assert "router_model" not in block["family"] and "router_api_id" not in block["family"]
    # A later expansion leaves the Router's own choice alone.
    ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"],
                                       "route_threshold": 70}, key="threshold")
    assert ok("GetResidentSettings", {"resident_id": router})["settings"]["model"] == "gpt-5.6-sol"
    for refused in (run('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': router}]}),):
        assert refused.error["code"] == "instruction.conflict" and "Router" in refused.error["message"]

    undone = ok("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"]}, key="unfamilize")

    view = graph(lineage)
    nodes = {node["id"] for node in view["nodes"]}
    assert view["leader_resident_id"] == first == undone["leader_resident_id"]
    assert _target_of(lineage, wire) == first
    assert {first, second, outsider} <= nodes and not {facade, steward, router} & nodes
    assert not [item for item in view["function_blocks"] if item.get("family")]


def test_the_facade_card_goes_beside_the_most_central_member(lineage, charters):
    """Familize 把门面放在最靠近成员中心的成员旁边

    门面在折叠时代表可能分散在大型 Lineage 中的成员，因此放在离成员中心最近的那个成员旁的空位，而不是第一个成员旁。

    :design: decision_44cf587c1721
    """
    # Folded, the facade stands for members that may be scattered over a large
    # Lineage, so it goes beside the member nearest their middle, not the first one.
    placed = {
        name: ok("CreateResident", {"lineage_id": lineage, "title": name, "provider": "codex", "x": x, "y": 40},
                 key=f"r-{name}")["resident_id"]
        for name, x in (("West", 10), ("Middle", 52), ("East", 90))
    }
    family = ok("Familize", {"lineage_id": lineage, "title": "Spread",
                             "resident_ids": [placed["West"], placed["Middle"], placed["East"]]}, key="familize-spread")
    nodes = {node["id"]: node for node in graph(lineage)["nodes"]}
    facade = nodes[family["facade_resident_id"]]

    def distance(resident_id: str) -> float:
        other = nodes[resident_id]
        return math.hypot((facade["x"] - other["x"]) * 12.8, (facade["y"] - other["y"]) * 9.0)

    assert distance(placed["Middle"]) < min(distance(placed["West"]), distance(placed["East"]))


def test_familize_needs_one_member_and_updates_the_live_roster(lineage, charters):
    """Familize 至少需要一个成员且路由随成员变化更新

    :module: platform.core"""
    only = resident(lineage, "Alone")

    empty = run("Familize", {"lineage_id": lineage, "resident_ids": []})

    assert empty.error["code"] == "instruction.invalid_arguments"
    assert charters == []

    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [only]})
    facade = _find_resident(family["facade_resident_id"])
    assert family_facade.family_members(facade) == [only]
    assert family["steward_resident_id"] and family["router_resident_id"]
    assert "family-work-guide.md" in charters[0][1]

    # Rebinding changes the existing route's arguments; no rebuilding a Family
    # or switching a mode is needed, including empty -> one after restoration.
    second = resident(lineage, "Another")
    for number, members in enumerate(([only, second], [only], [], [only])):
        ok("UpdateFamily", {"lineage_id": lineage, "family_id": family["family_id"],
                                            "add_member_ids": [rid for rid in members if rid not in family_facade.family_members(facade)],
                                            "remove_member_ids": [rid for rid in family_facade.family_members(facade) if rid not in members]}, key=f"members-{number}")
        assert family_facade.family_members(facade) == sorted(members)
        from management_portal.society_service.family.definition import family_elements
        view = graph(lineage)
        block = next(b for b in view['function_blocks'] if b['id'] == family['function_block_id'])
        generated = [e for e in family_elements(view,block) if e['kind'] in {'component','wire'}]
        assert {e['key'] for e in generated} == {'facade_inbox','watch_facade','router','route','route_relay','relay'}
        route_id = next(e['id'] for e in generated if e['key']=='route')
        route = next(w for w in view['program']['wires'] if w['id']==route_id)
        assert 'members' not in route['config']['invoke_profiles']['effect']['arguments']
        diagnostics = ok("GetLineageDiagnostics", {"lineage_id": lineage})
        assert diagnostics["runnable"], diagnostics["diagnostics"]

    ok("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"]})
    assert _find_resident(only) and _find_resident(second)


@pytest.mark.parametrize("entry", ["selection", "lineage", "template", "override"])
def test_all_family_entries_use_saved_role_defaults(lineage, charters, entry, registered_portal_tools):
    from management_portal.society_service import templates
    from management_portal.society_service.templates.familize import TEMPLATE_ID
    template = templates.get(TEMPLATE_ID)
    body = {**template["body"], "resident_settings": {
        "router": {"provider": "codex", "settings": {"model": "gpt-5.6-luna", "reasoning_effort": "max"}},
        "steward": {"provider": "codex", "settings": {"model": "gpt-6-astra", "reasoning_effort": "high"}},
    }}
    templates.update(TEMPLATE_ID, {"body": body}, ACTOR)
    member = resident(lineage, "Member")
    if entry == "template":
        result = ok("ApplyTemplate", {"lineage_id": lineage, "template_id": TEMPLATE_ID,
                                     "target": {"kind": "resident", "resident_ids": [member]}})
    elif entry == "override":
        result = ok("Familize", {"lineage_id": lineage, "resident_ids": [member],
                                 "resident_settings": {"router": {"settings": {"reasoning_effort": "low"}}}})
    else:
        result = ok("Familize", {"lineage_id": lineage, **({"scope": "lineage"} if entry == "lineage"
                    else {"resident_ids": [member]})})
    for role in ("router", "steward"):
        settings = ok("GetResidentSettings", {"resident_id": result[role + "_resident_id"]})["settings"]
        assert settings["model"] == body["resident_settings"][role]["settings"]["model"]
        assert settings["reasoning_effort"] == ("low" if entry == "override" and role == "router" else
                                                body["resident_settings"][role]["settings"]["reasoning_effort"])


def test_existing_lineage_family_does_not_reload_a_deleted_recipe(lineage, charters):
    from management_portal.society_service import templates
    from management_portal.society_service.templates.familize import TEMPLATE_ID

    resident(lineage, "Member")
    created = ok("Familize", {"lineage_id": lineage, "scope": "lineage"})
    templates.delete(TEMPLATE_ID)
    try:
        replay = ok("Familize", {"lineage_id": lineage, "scope": "lineage"}, key="already-family")
        assert replay["family_id"] == created["family_id"]
        with pytest.raises(KeyError):
            templates.get(TEMPLATE_ID)
    finally:
        templates.restore(TEMPLATE_ID, ACTOR)


@pytest.mark.empty_execution_registrations
@pytest.mark.parametrize("entry", ["lineage", "selection", "template"])
def test_family_creation_with_only_kimi_keeps_unspecified_roles_unassigned(lineage, charters, tmp_path, monkeypatch, entry, registered_portal_tools):
    """Kimi-only installations create every Family role without probing Codex."""
    from management_portal.execution.accounts import registrations as accounts
    from management_portal.execution.providers import kimi_provider_catalog
    from management_portal.society_service.templates.familize import TEMPLATE_ID
    accounts.create_registration({"account_id": "kimi_only", "provider": "kimi",
        "kind": "subscription_login", "route_id": "kimi_only",
        "config": {"account_dir": str(tmp_path / "kimi-account")}}, ACTOR)
    monkeypatch.setattr(kimi_provider_catalog, "catalog", lambda row:
        {"models": ["kimi-code/k3"], "default_model": "kimi-code/k3"})
    member = ok("CreateResident", {"lineage_id": lineage, "title": "Kimi member", "provider": "kimi", "account_id": "kimi_only"})["resident_id"]
    if entry == "template":
        family = ok("ApplyTemplate", {"lineage_id": lineage, "template_id": TEMPLATE_ID,
            "target": {"kind": "resident", "resident_ids": [member]}})
    else:
        family = ok("Familize", {"lineage_id": lineage,
            **({"scope": "lineage"} if entry == "lineage" else {"resident_ids": [member]})})
    assert accounts.registrations("codex") == []
    for role in ("facade", "steward", "router"):
        record = _find_resident(family[role + "_resident_id"])
        settings = ok("GetResidentSettings", {"resident_id": record["resident_id"]})["settings"]
        assert not record["backend_route_id"]
        assert not settings.get("backend_role")
        assert not settings.get("model")
        assert not settings.get("reasoning_effort")


def test_the_router_and_steward_start_with_what_was_chosen_when_placing_the_family(lineage, charters, registered_portal_tools):
    """放入 Family 时为 Router 与 steward 选的后端和设置用于新建它们

    未配置角色保留待选状态。显式角色设置选择 Provider、模型与推理强度，门面、绑定槽或字段不对的设置被拒绝。

    :design: decision_44cf587c1721, decision_5b5653c3eaa5
    """
    from tests.support.model_api_test_support import DEEPSEEK_PRIMARY, register_apis
    register_apis(DEEPSEEK_PRIMARY)
    from management_portal.society_service.templates.familize import KIND
    roles = {role["key"]: role for role in KIND.describe({})["roles"]}
    assert "provider" not in roles["router"]
    assert not roles["router"].get("settings")

    first, second = resident(lineage, "First"), resident(lineage, "Second")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first], "title": "Chosen", "resident_settings": {
        "router": {"provider": "codex", "settings": {"model": "gpt-5.6-sol", "reasoning_effort": "low"}},
        "steward": {"provider": "claude"},
    }}, key="familize-chosen")
    settings = ok("GetResidentSettings", {"resident_id": family["router_resident_id"]})["settings"]
    assert (settings["model"], settings["reasoning_effort"]) == ("gpt-5.6-sol", "low")
    assert _find_resident(family["steward_resident_id"])["backend"] == "claude"

    # Another Provider leaves the slot's Codex settings behind.
    other = ok("Familize", {"lineage_id": lineage, "resident_ids": [second], "title": "Elsewhere",
                            "resident_settings": {"router": {"provider": "claude"}}}, key="familize-claude-router")
    assert _find_resident(other["router_resident_id"])["backend"] == "claude"
    assert ok("GetResidentSettings", {"resident_id": other["router_resident_id"]})["settings"].get("model") != "gpt-6.1-sol"

    # The facade runs no turns of its own, so there is nothing to choose for it.
    third = resident(lineage, "Third")
    for resident_settings in ({"facade": {"provider": "claude"}}, {"members": {}}, {"router": {"model": "x"}}):
        refused = run("Familize", {"lineage_id": lineage, "resident_ids": [third], "resident_settings": resident_settings})
        assert refused.error["code"] == "instruction.invalid_arguments", resident_settings


def _family(lineage_id: str, family_id: str) -> dict:
    return next(item for item in graph(lineage_id)["function_blocks"] if family_id in {item["id"], item.get("family", {}).get("resource_id")})["family"]


def _elements(lineage_id: str, family_id: str) -> set:
    from management_portal.society_service.family.definition import family_elements
    body = graph(lineage_id)
    parent = next(item for item in body['function_blocks'] if family_id in {item['id'], item.get('family', {}).get('resource_id')})
    return {e['id'] for e in family_elements(body, parent)}


@pytest.mark.parametrize("role", ["facade", "steward", "router"])
def test_apply_changes_preserves_family_internal_residents(lineage, charters, role):
    """ApplyLineageChanges 拒绝删除 Family 内部角色"""
    first, second = (resident(lineage, name) for name in ("Auth", "Pages"))
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second]}, key="family-protection")
    resident_id = family[f"{role}_resident_id"]
    refused = run("ApplyLineageChanges", {"lineage_id": lineage, "operations": [
        {"op": "delete", "kind": "resident", "id": resident_id},
    ]})
    assert refused.error["code"] == "instruction.conflict", refused.error
    assert resident_id in {node["id"] for node in graph(lineage)["nodes"]}


def test_deleted_members_leave_the_family_and_keep_identity(lineage, charters):
    """删除成员将其移出 Family 并保留历史身份

    :module: lineage.team
    :design: decision_44cf587c1721
    :design-point:
    """
    from management_portal.society_service.resident.catalog import get_catalog

    first, second, third = (resident(lineage, name) for name in ("Auth", "Pages", "Docs"))
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second, third]}, key="familize-delete")
    other = ok("Familize", {"lineage_id": lineage, "resident_ids": [resident(lineage, "Other")]}, key="other-family")
    from management_portal.society_service.changes import collect_changes
    with collect_changes() as changes:
        receipt = ok('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': third}]}, key='delete-third')
    assert third in receipt['deleted_ids']
    assert _family(lineage, family["family_id"])["members"] == sorted([first, second])
    assert ("resident", family["facade_resident_id"], "projection") in [change[:3] for change in changes]
    assert ("resident", other["facade_resident_id"], "projection") not in [change[:3] for change in changes]
    assert get_catalog().get_historical(third)["deleted_at"]
    assert not any(node["id"] == third for node in graph(lineage)["nodes"])
    with collect_changes() as changes:
        replay = ok('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': third}]}, key='delete-third')
        assert {key: replay[key] for key in ('revision', 'created_ids', 'updated_ids', 'deleted_ids')} == {
            key: receipt[key] for key in ('revision', 'created_ids', 'updated_ids', 'deleted_ids')}
    assert not any(change[2] == "projection" for change in changes)
    steward = run('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': family['steward_resident_id']}]})
    assert steward.error["code"] == "instruction.conflict"


def test_a_member_moved_to_another_lineage_leaves_the_family(lineage, charters):
    """迁到其他 Lineage 的成员离开 Family，名册、Router 候选和监听连线随之更新

    成员的继承边断开并列在回执中；门面、Router、steward 和其余成员不变，steward 以门面身份收到结构信号。门面、Router、steward 不能单独迁出，被拒绝时什么都不变。

    :module: lineage.team
    :design: decision_44cf587c1721, decision_6591e7793116
    """
    from management_portal.society_service.lineage import graph_edits as lineage_graph_edits

    first, second, third = (resident(lineage, name) for name in ("Auth", "Pages", "Menu"))
    lineage_graph_edits._apply_lineage_graph_patch(lineage, {"patch": {"edges": [
        {"id": "edge_000000000001", "type": "inheritance", "source": first, "target": third},
    ]}, "history_reason": "test fork"}, ACTOR, synchronize_external_projections=False)
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second, third]}, key="familize-move")
    target = ok("CreateLineage", {"title": "Elsewhere", "project_id": "project_test"}, key="move-target")["lineage_id"]

    notes = len(charters)
    moved = ok('MoveLineageObjects', {'lineage_id': lineage, 'object_ids': [third], 'target_lineage_id': target, 'allow_empty_source': True}, key='move-member')
    assert moved["source_lineage_id"] == lineage and moved["target_lineage_id"] == target
    assert [item["id"] for item in moved["detached"]] == ["edge_000000000001"]

    source = graph(lineage)
    assert _family(lineage, family["family_id"])["members"] == sorted([first, second])
    assert third not in {node["id"] for node in source["nodes"]}
    assert source["edges"] == []

    def mentions(value) -> bool:
        if isinstance(value, dict):
            return any(mentions(item) for item in value.values())
        if isinstance(value, list):
            return any(mentions(item) for item in value)
        return value == third

    assert not mentions(source["program"]) and not mentions(source["function_blocks"])
    assert {family[f"{role}_resident_id"] for role in ("facade", "router", "steward")} <= {node["id"] for node in source["nodes"]}
    assert third in {node["id"] for node in graph(target)["nodes"]}
    assert not graph(target)["function_blocks"]

    # The steward hears it once, as the facade.
    assert len(charters) == notes + 1
    steward, content, _, sender = charters[-1]
    assert (steward, sender) == (family["steward_resident_id"], family["facade_resident_id"])
    assert third in content and target in content

    before = graph(lineage)
    for role in ("facade", "router", "steward"):
        refused = run('MoveLineageObjects', {'lineage_id': lineage, 'object_ids': [family[f'{role}_resident_id']], 'target_lineage_id': target, 'allow_empty_source': True})
        assert refused.status == "failed" and "Family" in refused.error["message"], refused.error
    assert graph(lineage)["revision"] == before["revision"]


@pytest.mark.parametrize("origin", ["external_workflow", "other_family"])
def test_member_move_rejects_external_workflow_references(lineage, charters, origin):
    """迁出成员仍拒绝本 Family 之外的工作流引用"""
    from management_portal.society_service.family.definition import family_elements

    member = resident(lineage, "Moving member")
    outsider = resident(lineage, "External owner")
    ok("Familize", {"lineage_id": lineage, "resident_ids": [member]}, key="member-family")
    if origin == "other_family":
        other = ok("Familize", {"lineage_id": lineage, "resident_ids": [outsider]}, key="other-family")
        view = graph(lineage)
        block = next(b for b in view["function_blocks"] if b["id"] == other["function_block_id"])
        source = next(e["id"] for e in family_elements(view, block) if e["key"] == "facade_inbox")
        wire = create_graph_object(lineage, "wire", {"kind": "watch", "source": source, "target": member})
    else:
        wire = _wire(lineage, member, "external-workflow", shared_with=outsider)
    target = ok("CreateLineage", {"title": "Elsewhere", "project_id": "project_test"}, key="external-target")["lineage_id"]
    source_before, target_before = graph(lineage), graph(target)
    refusal = run("MoveLineageObjects", {"lineage_id": lineage, "object_ids": [member],
                  "target_lineage_id": target, "allow_empty_source": True})
    assert refusal.status == "failed" and f"wires/{wire}" in refusal.error["message"], refusal.error
    source_after, target_after = graph(lineage), graph(target)
    for before, after in ((source_before, source_after), (target_before, target_after)):
        assert after["revision"] == before["revision"]
        assert after["function_blocks"] == before["function_blocks"]
        assert after["program"] == before["program"]


def test_a_new_resident_joins_the_family_it_is_made_in(lineage, charters):
    """新 Resident 按创建者和创建位置加入 Family

    owner 在 Family 外新建的 Resident 不加入 Family，steward 也不会收到通知；在展开的 Family 中新建（指明 Family 实例）时立即加入，steward 以门面身份收到补齐认知的结构信号；成员新建的 Resident 不用指明就加入成员所在的 Family；steward 自己新建的成员加入时不通知它自己；指明的不是本 Lineage 的 Family 时什么都不创建。

    CASE-A 10-05: the owner's fork, made outside the Family, was added minutes later by the steward,
    which guessed from the Lineage's changes. Who joins now follows who made the Resident and where.

    :design: decision_44cf587c1721
    """

    first, second = (resident(lineage, name) for name in ("Auth", "Pages"))
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second]}, key="familize-join")
    block, steward, facade = family["family_id"], family["steward_resident_id"], family["facade_resident_id"]
    members = lambda: _family(lineage, block)["members"]  # noqa: E731
    notes = len(charters)

    # The owner's Resident made outside the Family stays outside; the steward hears nothing.
    outside = ok("CreateResident", {"lineage_id": lineage, "title": "Outside", "provider": "codex"}, key="join-outside")
    assert "family_id" not in outside and members() == sorted([first, second]) and len(charters) == notes

    # Made inside the expanded Family, it joins at once and the steward hears it from the facade.
    inside = ok("CreateResident", {"lineage_id": lineage, "title": "Inside", "provider": "codex",
                                   "family_id": block}, key="join-inside")
    assert inside["family_id"] == block and members() == sorted([first, second, inside["resident_id"]])
    assert charters[-1][0] == steward and charters[-1][3] == facade and "已加入 Family" in charters[-1][1]

    # A member's new Resident joins the member's Family without naming it.
    made = ok("CreateResident", {"lineage_id": lineage, "title": "Helper", "provider": "codex"},
              actor=first, key="join-member")
    assert made["family_id"] == block and made["resident_id"] in members()
    assert f"成员 Auth（{first}）" in charters[-1][1]

    # The steward's own new member needs no note to itself.
    notes = len(charters)
    split = ok("CreateResident", {"lineage_id": lineage, "title": "Split", "provider": "codex"},
               actor=steward, key="join-steward")
    assert split["resident_id"] in members() and len(charters) == notes

    # Naming something that is not a Family of this Lineage creates nothing.
    count = len(graph(lineage)["nodes"])
    wrong = run("CreateResident", {"lineage_id": lineage, "title": "Nowhere", "provider": "codex",
                                   "family_id": "fbi_000000000000"}, key="join-wrong")
    assert "不是这个 Lineage 中的 Family" in str(wrong.error) and len(graph(lineage)["nodes"]) == count


def test_unfamilize_stops_a_busy_steward_first_and_changes_nothing_while_it_is_still_stopping(lineage, charters, monkeypatch):
    """Unfamilize 先停止忙碌的 steward，未停下前不作改动

    steward 仍在工作时先停止其工作；在等待时间内没有停下则返回可重试冲突，leader 不交还；停下后正常解除。

    The steward is usually at work; deleting it used to fail after the leader was already handed back.

    :module: lineage.team
    :design: decision_44cf587c1721
    """

    from management_portal.society_service.lineage import resident_controls as lineage_resident_controls; from management_portal.society_service.resident import lifecycle_domain as resident_lifecycle_domain
    from management_portal.society_service.templates import familize as family_familize

    first, second = (resident(lineage, name) for name in ("Front", "Back"))
    ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": first}}, key="busy-leader")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second]}, key="busy-familize")
    steward = family["steward_resident_id"]
    busy, stopped = {steward}, []

    def quiesce(lineage_id, payload, actor):
        stopped.append(payload["target"])
        return {}

    monkeypatch.setattr(resident_lifecycle_domain, "resident_has_pending_work", lambda resident_id: resident_id in busy)
    monkeypatch.setattr(lineage_resident_controls, "quiesce_lineage_resident", quiesce)
    monkeypatch.setattr(family_familize, "ROLE_STOP_WAIT_SECONDS", 0.0)

    still = run("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"]})

    assert still.error["code"] == "instruction.conflict" and still.error["retryable"] is True
    assert set(stopped) == {family["facade_resident_id"], steward, family["router_resident_id"]}
    assert graph(lineage)["leader_resident_id"] == family["facade_resident_id"]  # nothing handed back yet

    busy.clear()
    undone = ok("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"]}, key="busy-unfamilize")
    assert graph(lineage)["leader_resident_id"] == first == undone["leader_resident_id"]
    assert steward in undone["deleted_resident_ids"]


def test_a_family_speaks_to_its_steward_only_as_its_facade(lineage, charters, monkeypatch):
    """Family 只以门面身份与 steward 往来

    成员完成工作触发的 steward Event 以门面为发送者，即使是 owner 直接给成员发的消息；Event 由 Lineage 自动化身份派发，提问者保留为发起者；章程与结构信号也由门面送达；steward 不能给自己的门面发消息。

    A steward's Events come from the facade, whoever messaged the member; the facade never hears the steward.

    :module: lineage.team
    :design: decision_44cf587c1721
    """

    from management_portal.society_service.lineage import domain as lineage_domain, resident_controls as lineage_resident_controls; from management_portal.society_service.resident import domain as resident_domain
    from management_portal.society_service.family.familize import facade_speaking_to
    from tests.support.isa_test_support import ACTOR

    first, second = (resident(lineage, name) for name in ("Auth", "Pages"))
    ok("UpdateLineage", {"lineage_id": lineage, "changes": {"leader_resident_id": first}}, key="speaker-leader")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second]}, key="familize-speaker")
    facade, steward = family["facade_resident_id"], family["steward_resident_id"]
    assert charters[0][0] == steward and charters[0][3] == facade  # the facade hands over the charter
    assert facade_speaking_to(graph(lineage), steward) == facade
    assert facade_speaking_to(graph(lineage), first) == ""

    dispatched = []
    original_dispatch = lineage_domain.dispatch_lineage_program_event

    def observe_dispatch(lineage_id, event_source_id, event, actor, **options):
        dispatched.append((actor, dict(event.identity)))
        return original_dispatch(lineage_id, event_source_id, event, actor, **options)

    monkeypatch.setattr(lineage_domain, "dispatch_lineage_program_event", observe_dispatch)
    sent = []
    monkeypatch.setattr(lineage_resident_controls, "_send_node_message", lambda node, prompt, actor, **options: sent.append(
        (str(node.get("id") or ""), actor, prompt),
    ) or {"message_id": "msg_" + f"{len(sent):032x}"})
    monkeypatch.setattr(lineage_domain, "_send_node_message", lambda node, prompt, actor, **options: sent.append(
        (str(node.get("id") or ""), actor, prompt),
    ) or {"message_id": "msg_" + f"{len(sent):032x}"})
    from tests.support.society_service_test_support import record_terminal_execution
    record_terminal_execution(first, "msg_" + "1" * 32, ACTOR)
    # A committed Execution completion wakes the matching observer.
    lineage_domain.lineage_program_terminal_reconciliation.dispatch_program_resident_work_finished(
        lineage, first, "msg_" + "1" * 32, ACTOR, ports=lineage_domain._program_terminal_ports(),
    )
    assert not sent  # Successful completion performs an Effect check, never wakes the steward.
    # Native maintenance consumes the terminal receipt without spawning graph Effects.
    assert dispatched == []

    accepted = resident_domain.deliver_resident_message_content(facade, steward, "我把记忆库更新了")
    assert accepted["message_id"]


def test_the_steward_hears_its_notes_from_the_facade_and_stays_out_of_the_owners_conversations(lineage, monkeypatch):
    """steward 的章程、结构信号和 info 都以门面身份真实送达，steward 不进入 owner 的会话列表

    不替换投递函数：Familize 的章程、成员移入回收站与恢复的结构信号、owner 发给门面的 info 都以门面为发送者、owner 为发起者写入 steward 对话；owner 的会话活动里只有门面，没有 steward。修复前移入回收站会因发送者与当前操作身份不符而失败。

    The charter and info notes reach the steward as the facade, really delivered.

    Whoever caused a note is only its initiator, so the owner's conversation
    list never shows the steward, a part of the Family hidden behind its facade.

    :importance: P1
    :design: decision_44cf587c1721
    """

    from management_common.operation.identity import operation_identity_scope
    from management_common.principal.principal_core import OperationIdentity
    from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
    from tests.support.isa_test_support import ACTOR

    delivered = []
    deliver = resident_intake_domain.deliver_resident_message_content

    def observe(resident_id, actor, content, *args, **options):
        result = deliver(resident_id, actor, content, *args, **options)
        delivered.append((resident_id, result["message_id"]))
        return result

    monkeypatch.setattr(resident_intake_domain, "deliver_resident_message_content", observe)
    first, second, third = (resident(lineage, name) for name in ("Auth", "Pages", "Docs"))
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second, third],
                             "goal": "维护 Portal 登录"}, key="familize-notes")
    facade, steward = family["facade_resident_id"], family["steward_resident_id"]
    # An info the owner sends the facade reaches the steward at once, also from the facade.
    with operation_identity_scope(OperationIdentity.for_actor(ACTOR)):
        resident_intake_domain.deliver_resident_message_content(
            facade, ACTOR, "登录页改到周五上线。", activation_policy="attach_to_next",
        )

    repository = resident_conversation_stream.get_repository()
    notes = [repository.message(target, message_id) for target, message_id in delivered if target == steward]
    texts = ["".join(part.get("text") or "" for part in item["content_parts"]) for item in notes]
    assert len(notes) == 2
    assert "Family 已创建" in texts[0] and "family-work-guide.md" in texts[0]
    assert '"content": "登录页改到周五上线。"' in texts[1] and "family-work-guide.md" in texts[1]
    assert '定向转告' in texts[1]
    assert {(item["origin"]["sender"]["id"], item["origin"]["initiated_by"]["id"]) for item in notes} == {
        (facade, ACTOR),
    }
    # The info waits in the facade's Mailbox for its next request; it is the owner's activity there.
    activity = repository.actor_activity(ACTOR)
    assert facade in activity and steward not in activity


def test_family_chat_lists_only_active_router_steward_and_members(lineage, charters):
    """Family 对话仅列出活跃 Router、steward 和成员

    :module: lineage.team
    :design: decision_44cf587c1721
    :design-point:
    """
    from management_portal.society_service.family import facade as family_facade
    first, second = (resident(lineage, name) for name in ("Auth", "Pages"))
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second], "title": "Status view", "goal": "显示状态"}, key="status-family")
    facade = _find_resident(family["facade_resident_id"])
    presentation = family_facade.chat_presentation(facade)
    assert [(n["resident_id"], n["role"]) for n in presentation["nodes"]] == [
        (family["router_resident_id"], "router"), (family["steward_resident_id"], "steward"), *[(rid, "member") for rid in sorted([first, second])]]
    ok('ApplyLineageChanges', {'lineage_id': lineage, 'operations': [{'op': 'delete', 'kind': 'resident', 'id': second}]}, key='status-delete')
    presentation = family_facade.chat_presentation(facade)
    assert second not in {n["resident_id"] for n in presentation["nodes"]}


@pytest.mark.parametrize("instruction", ["DeleteResident", "ApplyLineageChanges"])
def test_a_deleted_member_leaves_the_routers_choices(lineage, instruction):
    """删除成员后 Router 候选列表即时移除该成员"""
    first, second, third = (resident(lineage, name) for name in ("Stays", "Also stays", "Leaves"))
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second, third]}, key="familize-leave")
    router = family["router_resident_id"]

    from management_portal.society_service.family import routing_context
    facade_id = family["facade_resident_id"]
    message_id = "msg_" + "a3" * 16
    resident_intake_domain.deliver_resident_message_content(facade_id, ACTOR, "Route this request", message_id=message_id)
    def choices():
        return sorted(item["resident_id"] for item in routing_context.read(facade_id, message_id, ACTOR)["members"]
                      if item["role"] == "member")

    assert choices() == sorted([first, second, third])
    if instruction == "DeleteResident":
        before = graph(lineage)
        retired = run(instruction, {"lineage_id": lineage, "resident_id": third})
        assert retired.error['code'] == 'instruction.unknown'
        assert graph(lineage) == before
    arguments = {
        "lineage_id": lineage, "operations": [{"op": "delete", "kind": "resident", "id": third}],
    }
    ok('ApplyLineageChanges', arguments, key="delete-leaving-member")

    assert choices() == sorted([first, second])
    # The Router is the same Resident as before.
    assert router in {node["id"] for node in graph(lineage)["nodes"]}


def test_a_members_new_title_reaches_its_steward_as_its_assigned_duty(lineage, charters):
    """成员改名后 steward 以门面身份收到结构信号，新标题即指定给它的分工

    owner 改成员标题时 steward 收到结构信号；同名保存、改门面或 Family 外的 Resident、steward 自己改名都不通知。

    CASE-A 10-11: renaming a member is how an owner assigns it work; the Router ranks titles above summaries."""

    first, second = (resident(lineage, name) for name in ("Mailbox", "Pages"))
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [first, second]}, key="familize-retitle")
    steward, facade = family["steward_resident_id"], family["facade_resident_id"]

    ok("UpdateResident", {"lineage_id": lineage, "resident_id": first, "title": "Menu 实现维护"}, key="retitle-owner")
    target, content, _, sender = charters[-1]
    assert (target, sender) == (steward, facade)
    assert f"把成员「Mailbox」（{first}）的标题改为「Menu 实现维护」" in content
    assert "owner 改过的标题以 owner 为准" in content

    # Saving the same title again, renaming the facade or a Resident outside the Family tells nobody.
    notes = len(charters)
    ok("UpdateResident", {"lineage_id": lineage, "resident_id": first, "title": "Menu 实现维护"}, key="retitle-same")
    ok("UpdateResident", {"lineage_id": lineage, "resident_id": facade, "title": "Family renamed"}, key="retitle-facade")
    outside = ok("CreateResident", {"lineage_id": lineage, "title": "Outside", "provider": "codex"}, key="retitle-outside")
    ok("UpdateResident", {"lineage_id": outside["lineage_id"], "resident_id": outside["resident_id"], "title": "Still outside"}, key="retitle-outside-rename")
    assert len(charters) == notes

    # The steward's own rename by stable duty needs no note to itself.
    ok("UpdateResident", {"lineage_id": lineage, "resident_id": second, "title": "Pages 与导航"}, actor=steward, key="retitle-steward")
    assert len(charters) == notes and _find_resident(second)["title"] == "Pages 与导航"


def test_unfamilize_drains_a_completion_queued_after_roles_stop(lineage, monkeypatch):
    """解除 Family 清理停止之后迟到的完成通知

    三个内部角色先关闭接单并停止；最终清队列与删除由 Program 执行权保护，保留成员，不需人工删除迟到通知。

    :module: resident.identity
    :design: decision_44cf587c1721
    """
    from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
    from management_portal.society_service.templates import familize as family_familize
    from tests.support.isa_test_support import ACTOR

    member = resident(lineage, "Member")
    with monkeypatch.context() as setup:
        setup.setattr(resident_intake_domain, "deliver_resident_message_content", lambda *_a, **_kw: {})
        family = ok("Familize", {"lineage_id": lineage, "resident_ids": [member]}, key="late-completion-family")
    steward = family["steward_resident_id"]
    stop = family_familize._stop_roles
    deliveries = []

    def stop_then_deliver(*args, **kwargs):
        stop(*args, **kwargs)
        if deliveries:
            return
        response = resident_intake_domain.deliver_resident_message_content(
            steward, ACTOR, "Member completed", message_id="msg_11111111111111111111111111111111",
        )
        deliveries.append(response["message_id"])
        state = resident_conversation_stream.get_repository().current_state(steward)
        assert state["intake_state"] == "closed" and state["queued_count"] == 1

    monkeypatch.setattr(family_familize, "_stop_roles", stop_then_deliver)
    undone = ok("Unfamilize", {"lineage_id": lineage, "family_id": family["family_id"]}, key="late-completion-remove")
    assert steward in undone["deleted_resident_ids"]
    assert deliveries == ["msg_11111111111111111111111111111111"]
    assert {node["id"] for node in graph(lineage)["nodes"]} >= {member}


def test_subgraph_move_of_member_keeps_enclosing_family_intact(lineage, charters):
    """A normal selection expands to the enclosing Family, including its generated wires."""
    outsider = resident(lineage, "Outside")
    member = resident(lineage, "Inside")
    family = ok("Familize", {"lineage_id": lineage, "resident_ids": [member]})
    before = graph(lineage)
    wires = {w["id"] for w in before["program"]["wires"]}
    assert wires
    target = ok("CreateLineage", {"title": "Target", "project_id": "project_test"})["lineage_id"]
    moved = ok("MoveLineageObjects", {
        "lineage_id": lineage, "target_lineage_id": target, "object_ids": [member],
    })
    assert family["function_block_id"] in moved["moved_ids"]
    assert {node["id"] for node in graph(lineage)["nodes"]} == {outsider}
    after = graph(target)
    assert next(b["family"]["members"] for b in after["function_blocks"] if b["id"] == family["function_block_id"]) == [member]
    assert {w["id"] for w in after["program"]["wires"]} == wires


def test_member_updates_compare_only_touched_members(lineage, charters):
    first, second, third = [resident(lineage, title) for title in ('First', 'Second', 'Third')]
    family = ok('Familize', {'lineage_id': lineage, 'resident_ids': [first]})
    target = {'lineage_id': lineage, 'family_id': family['family_id']}
    revision = graph(lineage)['revision']
    ok('UpdateFamily', {**target, 'add_member_ids': [second]}, version=revision)
    ok('UpdateFamily', {**target, 'add_member_ids': [third]}, version=revision)
    conflict = run('UpdateFamily', {**target, 'remove_member_ids': [second]}, version=revision)
    assert conflict.error['code'] == 'instruction.conflict'
    facade = _find_resident(family['facade_resident_id'])
    assert set(family_facade.family_members(facade)) == {first, second, third}


def test_nested_router_nomination_relays_only_to_checked_direct_facade(lineage, charters):
    """A nested nomination keeps the original request and never bypasses either facade."""
    from management_portal.society_service import relay_domain
    from management_portal.society_service.family.definition import FAMILY_ROUTE_RELAY_SCRIPT
    from management_portal.society_service.lineage.effect_script import CallResult, Interpreter, parse

    specialist, sibling = (resident(lineage, title) for title in ("Design", "Development"))
    outer = ok("Familize", {"lineage_id": lineage, "resident_ids": [specialist, sibling]})
    child = ok("Familize", {"lineage_id": lineage, "resident_ids": [specialist]})
    facade = outer["facade_resident_id"]
    child_id = child["facade_resident_id"]
    mid = "msg_" + "a" * 32
    denied = {"status": "unavailable", "reason": "not_member"}
    assert relay_domain.check_target(facade, specialist, ACTOR) == denied
    assert relay_domain.check_target(facade, specialist, facade, message_id=mid) == denied
    assert relay_domain.check_target(facade, child["router_resident_id"], facade) == denied
    assert relay_domain.check_target(facade, child["steward_resident_id"], facade) == denied
    assert relay_domain.check_target(child_id, sibling, child_id) == denied
    assert relay_domain.check_target(facade, specialist, facade) == {**denied, "via_facade_id": child_id}
    wrapper = ok("Familize", {"lineage_id": lineage, "resident_ids": [child_id]})
    direct = wrapper["facade_resident_id"]
    inputs = {"event": {"id": "event_fedcba9876543210", "payload": {
        "input_business_ref": f"family-route/{facade}/message/{mid}"}},
        "packet": {"message": {"text": "Design", "data": {
            "target": specialist, "scope": "in", "confidence": 98, "continue_previous": True}}},
        "arguments": {"steward": outer["steward_resident_id"], "threshold": 60}, "endpoint": {}}
    calls = []

    def execute(request):
        calls.append((request.instruction, request.arguments))
        if request.instruction == "CheckRelayTarget":
            return CallResult(True, relay_domain.check_target(actor=facade, **request.arguments))
        return CallResult(True, {"status": "relayed"})

    result = Interpreter(parse(FAMILY_ROUTE_RELAY_SCRIPT), inputs, execute).run()
    assert result.status == "succeeded", (result, calls)
    assert calls == [
        ("CheckRelayTarget", {"resident_id": facade, "member_id": specialist}),
        ("CheckRelayTarget", {"resident_id": facade, "member_id": direct}),
        ("RelayRequest", {"resident_id": facade, "message_id": mid, "member_id": direct,
                          "continue_previous": True}),
    ]
