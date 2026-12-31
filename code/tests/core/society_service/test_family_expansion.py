"""Member expansion from actual Family review and user decisions.

:module: lineage.family
:design: decision_44cf587c1721, decision_328fb2548b8f, decision_89b9df038a95
"""
from __future__ import annotations

import pytest
from management_portal.society_service.family import facade
from management_portal.society_service.lineage import reads
from management_portal.society_service.resident import catalog, conversation_stream
from tests.support.family_familize_test_support import charters, future_creation_store, lineage, resident
from tests.support.family_tasks_test_support import configured_family
from tests.support.resident_delivery_test_support import REAL_DELIVER_RESIDENT_INPUT
from management_portal.society_service.resident.intake_domain import deliver_resident_message_content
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


@pytest.fixture(params=["ordinary", "personal"])
def comparable_family(request):
    if request.param == "ordinary":
        body, block = request.getfixturevalue("configured_family")
        return ACTOR, body["lineage_id"], block
    from management_portal.society_service import principal_hierarchy_domain
    request.getfixturevalue("owners")
    request.getfixturevalue("permissions").users("newcomer")
    owner = "newcomer"
    ama = principal_hierarchy_domain.ensure_personal_ama(owner, owner)
    assistant = principal_hierarchy_domain.ensure_personal_assistant(owner, ama["resident_id"], owner)
    lid = assistant["lineage_id"]
    block = next(b for b in reads.get_lineage(lid, owner)["function_blocks"] if b.get("family"))
    return owner, lid, block


def test_automatic_expansion_without_backlog(comparable_family, monkeypatch):
    from management_portal.society_service.family import tasks
    owner, lid, block = comparable_family
    family = block["family"]
    target = {"lineage_id": lid, "family_id": family["resource_id"]}
    steward = family["steward"]
    assert "member_expansion" not in family
    ok("UpdateFamily", {**target, "review_interval_seconds": 1800}, actor=owner)
    saved = ok("UpdateFamily", {**target, "member_expansion_mode": "auto"}, actor=owner)
    assert saved["function_block"]["family"]["member_expansion"]["mode"] == "auto"
    for role in ("steward", "router"):
        _, _, guide = tasks.guide(catalog.get_catalog().get(family[role]))
        assert "默认 AMA" not in guide and "组织结构变更须先" not in guide
        assert ('scope="out"' if role == "router" else "自动模式") in guide
    proposal = requests(family, owner)
    rid = family["members"][0]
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
        key = (block["id"], rid, mid, "review")
        repo.commit_user_message(rid, repo.message(family["facade"], mid))
        repo.set_input_state(rid, mid, "queued")
        with db.read() as c:
            assert not jobs.current(c, jobs.DUTY, key)
            assert not jobs.current(c, jobs.DUTY, (block["id"], family["facade"], mid, "review"))
        repo.set_input_state(rid, mid, "completed")
        with db.read() as c:
            item = jobs.current(c, jobs.DUTY, key)
            assert jobs.current(c, jobs.DUTY, (*key[:3], "summary"))
            # Family coalesces completions into the next configured time boundary.
            seconds, aligned = c.execute("SELECT extract(epoch from (due - now())), "
                                         "mod(extract(epoch from due), 1800) FROM (SELECT %s::timestamptz AS due) t",
                                         (item["payload"]["review_until"],)).fetchone()
            assert -2 < seconds <= 1800 and aligned == 0
            assert c.execute("SELECT policy_review_seconds FROM families WHERE family_id=%s",
                             (block["id"],)).fetchone()[0] == 1800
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
    new, = set(members) - set(family["members"])
    if family.get("personal_ama_id"):
        assert catalog.get_catalog().get(new)["personal_owner_id"] == owner
    assert facade.is_relay_target(catalog.get_catalog().get(family["facade"]), new)
    # The ordinary fixture intercepts organization memos while assembling roles.
    # Restore the real intake for the subsequent end-to-end business request.
    from management_portal.society_service.resident import protocol, intake_domain
    monkeypatch.setattr(intake_domain, "deliver_resident_message_content", deliver_resident_message_content)
    monkeypatch.setattr(protocol, "deliver_resident_input", REAL_DELIVER_RESIDENT_INPUT)
    next_id = ok("DeliverMessage", {"resident_id": family["facade"], "message": {
        "content_parts": [{"type": "text", "text": "整理第三个月财报"}]}}, actor=owner)["message_id"]
    next_request = {"resident_id": family["facade"], "message_id": next_id}
    candidates = ok("GetRelayContext", {**next_request, "section":"members"}, actor=family["router"])
    assert any(r["resident_id"] == new and r["availability"] == "known" for r in candidates["members"])
    delivered = ok("RelayRequest", {**next_request, "member_id":new, "reason":"月报职责已有成员承接"},
                   actor=family["router"])
    assert repo.message(new, delivered["message_id"])["author_id"] == owner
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

def test_same_off_and_confirmation_contract(comparable_family):
    owner, lid, block = comparable_family
    family = block["family"]
    target = {"lineage_id": lid, "family_id": block["id"]}
    steward = family["steward"]
    def configure(**args):
        return ok("UpdateFamily", {**target, **args}, actor=owner)["function_block"]["family"]
    proposal = requests(family, owner)
    args = {**target, "member_proposal": proposal}
    configure(member_expansion_mode="off")
    assert run("UpdateFamily", args, actor=steward).error
    assert run("CreateResident", {**target, "title":"不能绕过"}, actor=steward).error
    configure(member_expansion_mode="suggest")
    pending = ok("UpdateFamily", args, actor=steward)["function_block"]["family"]
    assert set(pending["members"]) == set(family["members"])
    decision = {"id":pending["member_expansion"]["proposal"]["id"], "action":"accept"}
    assert run("UpdateFamily", {**target, "member_decision":decision}, actor=steward).error
    made = configure(member_decision=decision)
    assert len(made["members"]) == len(family["members"]) + 1
    assert run("UpdateFamily", {**target, "member_decision":decision}, actor=owner).error


@pytest.mark.parametrize("mode", [None, "off", "suggest", "auto"])
def test_expansion_never_grants_other_organization_changes(mode):
    from management_portal.society_service.family.expansion import instruction
    family = {"member_expansion": {"mode": mode}} if mode else {}
    guide = instruction(family)
    assert "删除、移出、合并、改职责等仍须遵守已有授权" in guide
    assert instruction(dict(family, personal_ama_id="resident_private")) == guide
    if not mode:
        assert "不得自行开启" in guide
