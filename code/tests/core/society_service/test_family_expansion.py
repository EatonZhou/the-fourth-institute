"""Member expansion from actual Family review and user decisions.

:module: lineage.family
:design: decision_44cf587c1721, decision_328fb2548b8f, decision_89b9df038a95
"""
from __future__ import annotations

from management_portal.society_service import personal_assistant
from management_portal.society_service.family import facade, routing_context
from management_portal.society_service.lineage import reads
from management_portal.society_service.resident import catalog, conversation_stream
from tests.support.family_familize_test_support import charters, future_creation_store, lineage, resident
from tests.support.family_tasks_test_support import configured_family
from tests.support.isa_test_support import ACTOR, ok, run
from tests.support.cross_owner_storage_test_support import owners
from tests.support.permission_test_support import permissions


def requests(family, actor):
    repo = conversation_stream.get_repository()
    rid = family["facade"]
    ids = []
    for i, text in enumerate(("整理本月财报", "整理下一月财报")):
        mid = "msg_" + str(i + 1) * 32
        repo.commit_user_message(rid, {"message_id": mid, "role": "user", "author_id": actor,
                                        "content_parts": [{"type": "text", "text": text}]})
        repo.set_input_state(rid, mid, "queued")
        repo.set_input_state(rid, mid, "completed")
        ids.append(mid)
    return {"title": "财报分析", "responsibility": "跟踪月度财报", "reason": "每月有独立的财报任务",
            "request_message_ids": ids, "member_gaps": {m: "缺少长期财报维护职责" for m in family["members"]}}


def test_personal_automatic_expansion_without_backlog(owners, permissions, monkeypatch):
    from management_portal.society_service import principal_hierarchy_domain
    permissions.users("newcomer")
    ama = principal_hierarchy_domain.ensure_personal_ama("newcomer", "newcomer")
    assistant = principal_hierarchy_domain.ensure_personal_assistant("newcomer", ama["resident_id"], "newcomer")
    lid = assistant["lineage_id"]
    owner = "newcomer"
    block = next(b for b in reads.get_lineage(lid, owner)["function_blocks"] if b.get("family"))
    family = block["family"]
    target = {"lineage_id": lid, "family_id": family["resource_id"]}
    steward = family["steward"]
    assert "member_expansion" not in family
    record = catalog.get_catalog().get(steward)
    assert "新增、删除" in personal_assistant.instructions(record)
    saved = ok("UpdateFamily", {**target, "member_expansion_mode": "auto"}, actor=owner)
    assert saved["function_block"]["family"]["member_expansion"]["mode"] == "auto"
    assert "新增、删除" not in personal_assistant.instructions(record)
    proposal = requests(family, owner)
    from management_portal.society_service import background_tasks as jobs
    from management_portal.society_service.family import maintenance, maintenance_store
    from management_portal.society_service.publication_tasks import run_inline
    from management_portal.society_service.state_store import get_lineage_data_store
    db = get_lineage_data_store().database
    repo = conversation_stream.get_repository()
    reviews = []
    monkeypatch.setattr(repo, "state_snapshots", lambda ids: {
        rid: {"state": {"work_state": "idle", "intake_state": "open", "queued_count": 0}} for rid in ids})

    def capture(context, target, ref, message, policy="enqueue_and_trigger"):
        assert (target, ref) == (steward, "family-review")
        reviews.append(message["content_parts"][0]["text"])

    monkeypatch.setattr(maintenance, "send", capture)
    for mid in proposal["request_message_ids"]:
        key = (block["id"], family["facade"], mid, "review")
        db.write(lambda c: maintenance_store.wake(c, key))
        with db.read() as c:
            item = jobs.current(c, jobs.DUTY, key)
        assert run_inline(jobs.DUTY, item["task_id"], maintenance.run)
    with db.read() as c:
        notice, = c.execute(f"SELECT task_id FROM {jobs.table()} WHERE kind=%s AND subject=%s "
                            "AND payload->'key'->>3='review_notice' AND state='queued'",
                            (jobs.DUTY, block["id"])).fetchall()
    assert run_inline(jobs.DUTY, notice["task_id"], maintenance.run)
    review, = reviews
    assert all(word in review for word in ("没有积压", "同类需求", "自动模式", "已有成员能承接就复用", "一次新话题"))
    later = ok("GetPromptInjectionPreview", {"resident_id": steward, "turn": "later"}, actor=owner)
    assert any(p["id"] == "family_member_expansion" and p["sent"] for p in later["parts"])
    single = dict(proposal, request_message_ids=proposal["request_message_ids"][:1])
    assert "长期需求" in run("UpdateFamily", {**target, "member_proposal": single}, actor=steward).error["message"]
    covered = dict(proposal, member_gaps={})
    assert "缺口" in run("UpdateFamily", {**target, "member_proposal": covered}, actor=steward).error["message"]
    result = ok("UpdateFamily", {**target, "member_proposal": proposal}, actor=steward)
    members = result["function_block"]["family"]["members"]
    new, = set(members) - {ama["resident_id"]}
    assert catalog.get_catalog().get(new)["personal_owner_id"] == owner
    assert facade.is_relay_target(catalog.get_catalog().get(family["facade"]), new)
    candidates = routing_context.read(family["facade"], proposal["request_message_ids"][1], family["router"])
    assert new in {row["resident_id"] for row in candidates["members"]}
    assert run("UpdateFamily", {**target, "member_proposal": proposal}, actor=steward).error
    proposal["member_gaps"][new] = "重复提议"
    assert run("UpdateFamily", {**target, "member_proposal": proposal}, actor=steward).error
    from management_portal.society_service.lineage.human_notifications import list_actor_notifications
    assert sum(new in item["message"] for group in list_actor_notifications(owner)
               for item in group["notifications"]) == 1
    proposal["title"] = "财务助理"
    assert run("UpdateFamily", {**target, "member_proposal": proposal}, actor=steward).error
    loaded = ok("GetLineage", {"lineage_id": lid}, actor=owner)["lineage"]
    projected = next(b["family"] for b in loaded["function_blocks"] if b["id"] == block["id"])
    assert projected["member_expansion"]["mode"] == "auto"
    assert set(projected["members"]) == set(members)


def test_family_off_suggest_and_manual(configured_family):
    body, block = configured_family
    lid, family = body["lineage_id"], block["family"]
    steward = family["steward"]
    target = {"lineage_id": lid, "family_id": block["id"]}
    def update(**options):
        return ok("UpdateFamily", {**target, **options})["function_block"]["family"]
    assert update(member_expansion_mode="off")["member_expansion"]["mode"] == "off"
    assert run("UpdateFamily", {**target, "member_expansion_mode": "auto"}, actor=steward).error
    create = {**target, "title": "手工成员"}
    assert "不能直接增员" in run("CreateResident", create, actor=steward).error["message"]
    fork = {**target, "source_resident_id": family["members"][0]}
    assert "不能直接增员" in run("ForkResident", fork, actor=steward).error["message"]
    extra = resident(lid, "Manual")
    assert run("UpdateFamily", {**target, "add_member_ids": [extra]}, actor=steward).error
    assert extra in update(add_member_ids=[extra])["members"]
    assert "resident_id" in ok("CreateResident", create)
    current = update(member_expansion_mode="suggest")
    proposal = requests(current, ACTOR)
    request = {**target, "member_proposal": proposal}
    suggested = ok("UpdateFamily", request, actor=steward)["function_block"]["family"]
    assert suggested["members"] == current["members"]
    again = ok("UpdateFamily", request, actor=steward)["function_block"]["family"]
    assert again["member_expansion"] == suggested["member_expansion"]
    decision = {"id": suggested["member_expansion"]["proposal"]["id"], "action": "accept"}
    assert run("UpdateFamily", {**target, "member_decision": decision}, actor=steward).error
    assert run("CreateResident", {**create, "title": "越过建议"}, actor=steward).error
    confirmed = update(member_decision=decision)
    assert len(confirmed["members"]) == len(current["members"]) + 1
    assert confirmed["member_expansion"]["mode"] == "suggest" and "proposal" not in confirmed["member_expansion"]
    assert run("UpdateFamily", {**target, "member_decision": decision}).error


def test_declined_and_stale_suggestions_never_create_members(configured_family):
    body, block = configured_family
    family = block["family"]
    steward = family["steward"]
    target = {"lineage_id": body["lineage_id"], "family_id": block["id"]}
    ok("UpdateFamily", {**target, "member_expansion_mode": "suggest"})
    request = {**target, "member_proposal": requests(family, ACTOR)}
    pending = ok("UpdateFamily", request, actor=steward)["function_block"]["family"]["member_expansion"]["proposal"]
    declined = ok("UpdateFamily", {**target, "member_decision": {"id": pending["id"], "action": "decline"}})
    assert declined["function_block"]["family"]["members"] == family["members"]
    assert run("UpdateFamily", request, actor=steward).error
    ok("UpdateFamily", {**target, "member_expansion_mode": "auto"})
    assert run("UpdateFamily", request, actor=steward).error
    assert run("UpdateFamily", {**target, "member_decision": {"id": pending["id"], "action": "accept"}}).error


def test_existing_family_install_keeps_unset_policy(configured_family):
    from management_portal.society_service.family import storage
    from management_portal.society_service.state_store import get_lineage_data_store
    body, block = configured_family
    db = get_lineage_data_store().database
    with db.transaction() as c:
        c.execute("CREATE TEMP TABLE families(family_id text PRIMARY KEY) ON COMMIT DROP")
        c.execute("INSERT INTO families VALUES (%s)", (block["id"],))
        storage.install_member_expansion(c)
        storage.install_member_expansion(c)
        assert c.execute("SELECT member_expansion FROM families").fetchone()[0] is None


def test_proposal_waits_for_relayed_work_and_rechecks_roster(configured_family):
    body, block = configured_family
    family = block["family"]
    target = {"lineage_id": body["lineage_id"], "family_id": block["id"]}
    ok("UpdateFamily", {**target, "member_expansion_mode": "suggest"})
    proposal = requests(family, ACTOR)
    repo = conversation_stream.get_repository()
    source = family["facade"]
    root = proposal["request_message_ids"][0]
    member = family["members"][0]
    mid = "msg_" + "a" * 32
    repo.commit_user_message(member, {**repo.message(source, root), "message_id": mid})
    repo.set_input_state(member, mid, "queued")
    facade.record_relay_link(catalog.get_catalog().get(source), root, member, mid)
    request = {**target, "member_proposal": proposal}
    assert "已完成" in run("UpdateFamily", request, actor=family["steward"]).error["message"]
    repo.set_input_state(member, mid, "completed")
    pending = ok("UpdateFamily", request, actor=family["steward"])["function_block"]["family"]["member_expansion"]["proposal"]
    manual = resident(body["lineage_id"], proposal["title"])
    changed = ok("UpdateFamily", {**target, "add_member_ids": [manual]})["function_block"]["family"]
    assert "proposal" not in changed["member_expansion"]
    assert run("UpdateFamily", {**target, "member_decision": {"id": pending["id"], "action": "accept"}}).error
    proposal["member_gaps"][manual] = "重复职责"
    assert "已有同名成员" in run("UpdateFamily", request, actor=family["steward"]).error["message"]
