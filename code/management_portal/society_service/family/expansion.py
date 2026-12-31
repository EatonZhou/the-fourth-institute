"""Family-owned opt-in recruitment. Steward judges fit, the domain checks its mandate."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import secrets

from management_common.actor_identity import canonical_actor_id
from management_common.principal.principal_core import actor_principal

from . import familize as facts, owners

ACTIONS = frozenset({"member_expansion_mode", "member_proposal", "member_decision"})


@dataclass(frozen=True)
class _Join:
    family_id: str
    policy: dict
    members: frozenset[str]
    evidence: list[str]


# Limited to the registration that will publish the new identity and roster
# together. An ISA caller cannot grant itself an exception by supplying a flag.
_JOIN: ContextVar[_Join | None] = ContextVar("family_expansion_join", default=None)


def check_manual_join(block, actor):
    family = block["family"]
    if family.get("member_expansion") and canonical_actor_id(actor) == family["steward"]:
        raise ValueError("成员自动扩展已设置。Steward 不能直接增员，请按当前模式使用 UpdateFamily 的 member_proposal。")


def roster_change(block, actor, added):
    family = block["family"]
    policy = family.get("member_expansion")
    grant = _JOIN.get()
    authorized = grant and grant.family_id == block["id"]
    if authorized:
        if (policy != grant.policy or set(family["members"]) != grant.members or len(added) != 1):
            raise ValueError("成员或自动扩展设置已变化，请重新评估")
    elif added:
        check_manual_join(block, actor)
    if policy:
        policy.pop("proposal", None)
        if authorized:
            policy["handled"] = grant.evidence


def _human(lineage, actor):
    who = canonical_actor_id(actor)
    if actor_principal(who).kind != "user" or (
        lineage.get("lineage_membership") == "personal" and who != lineage.get("created_by")
    ):
        raise PermissionError("成员自动扩展设置和建议确认仅限有管理权限的用户")


def _text(value, field, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{field} 需要 1 到 {limit} 个字符")
    return value.strip()


def _review(family, proposal, actor):
    """Check traceable, separate user requests and a review of the entire live roster."""
    from management_portal import permission_system
    from ..resident import catalog, conversation_stream
    from . import facade

    if not isinstance(proposal, dict):
        raise ValueError("member_proposal 必须为对象")
    title = _text(proposal.get("title"), "title", 80)
    responsibility = _text(proposal.get("responsibility"), "responsibility", 600)
    reason = _text(proposal.get("reason"), "reason", 400)
    gaps = proposal.get("member_gaps")
    if not isinstance(gaps, dict) or set(gaps) != set(family["members"]):
        raise ValueError("请重新核对当前所有成员的职责与需求缺口")
    for gap in gaps.values():
        _text(gap, "member_gaps", 300)
    records = catalog.get_catalog().get_identity_records(family["members"])
    if any(str(r.get("title", "")).strip().casefold() == title.casefold() for r in records):
        raise ValueError("已有同名成员，请优先复用")
    source = family["facade"]
    mids = proposal.get("request_message_ids")
    if (not isinstance(mids, list) or not 2 <= len(mids) <= 10
            or not all(isinstance(mid, str) and mid for mid in mids) or len(set(mids)) != len(mids)):
        raise ValueError("长期需求须引用 2 到 10 条不同的门面用户请求")
    if not permission_system.allows(actor, "GetConversation", {"resident_id": source}):
        raise PermissionError("没有门面对话读取权限")
    repo = conversation_stream.get_repository()
    front = catalog.get_catalog().get(source)
    messages = repo.selected_messages(source, mids)
    states = repo.input_states_by_id([(source, mid) for mid in mids])
    for mid in mids:
        msg = messages.get(mid) or {}
        if (msg.get("role") != "user" or not msg.get("author_id")
                or actor_principal(msg["author_id"]).kind != "user"
                or facade.project_input_state(front, mid, states.get((source, mid), {})).get("state") != "completed"
                or repo.message_business_ref(source, mid).startswith("duty/")):
            raise ValueError("须引用本门面已完成的用户业务请求")
    return {"title": title, "responsibility": responsibility, "reason": reason,
            "member_gaps": gaps, "request_message_ids": mids}


def _notify(lineage, block, actor, proposal, *, created=""):
    from ..lineage.human_notifications import create_notification

    family = block["family"]
    contact = owners.recovery_contact(family, lineage) or family["member_expansion"].get("contact")
    if not contact:
        raise ValueError("没有可接收增员通知的 Family 创建人")
    title = "已新增成员" if created else "建议新增成员"
    detail = f"成员 {created}" if created else "请在门面设置的「成员自动扩展」中确认或拒绝。"
    create_notification(lineage["lineage_id"], title=f"{family['title']} · {title}",
                        message=f"「{proposal['title']}」{proposal['responsibility']}\n{proposal['reason']}\n{detail}",
                        recipients=[contact], created_by=actor,
                        notification_id="human_notice_" + proposal["id"] + ("_created" if created else ""))


def apply(arguments, actor):
    from ..state_store import get_lineage_data_store
    from ..lineage import graph_edits
    from management_portal import permission_system

    lineage_id = arguments["lineage_id"]
    keys = set(arguments) - {"lineage_id", "family_id"}
    if len(keys) != 1 or not keys <= ACTIONS:
        raise ValueError("成员自动扩展操作请单独提交")
    _, initial = facts.read_family(lineage_id, arguments["family_id"], actor)
    fid = initial["id"]
    db = get_lineage_data_store().database
    lock = sha256(f"{db.schema}:family-expansion:{fid}".encode()).digest()
    with db.advisory_lock(int.from_bytes(lock[:8], "big", signed=True)):
        lineage, block = facts.read_family(lineage_id, fid, actor)
        family = block["family"]
        policy = family.get("member_expansion", {})
        pending = policy.get("proposal")
        mode = policy.get("mode")
        proposal = None

        def save(value):
            def edit(body):
                current = facts.family_block(body, fid)["family"]
                if current.get("member_expansion", {}) != policy or set(current["members"]) != set(family["members"]):
                    raise ValueError("名册或设置已变化，请刷新后重试")
                current["member_expansion"] = value
            updated, _ = graph_edits.commit_lineage_edit(lineage_id, actor, edit, reason="UpdateFamily：成员自动扩展")
            return facts.family_block(updated, fid)

        if "member_expansion_mode" in keys:
            _human(lineage, actor)
            selected = arguments["member_expansion_mode"]
            if selected not in ("off", "suggest", "auto"):
                raise ValueError("未知成员自动扩展模式")
            if selected != mode:
                next_policy = {k: v for k, v in policy.items() if k in {"handled", "declined"}}
                next_policy["mode"] = selected
                if not owners.recovery_contact(family, lineage):
                    next_policy["contact"] = canonical_actor_id(actor)
                block = save(next_policy)
        elif "member_decision" in keys:
            _human(lineage, actor)
            decision = arguments["member_decision"]
            if (mode != "suggest" or not pending or not isinstance(decision, dict)
                    or decision.get("id") != pending["id"] or decision.get("action") not in ("accept", "decline")):
                raise ValueError("建议已失效或决定无效，请刷新后重试")
            if decision["action"] == "decline":
                block = save({**{k: v for k, v in policy.items() if k != "proposal"},
                              "declined": pending["request_message_ids"]})
            else:
                proposal = {**_review(family, pending, actor), "id": pending["id"]}
        else:
            if canonical_actor_id(actor) != family["steward"] or mode not in ("suggest", "auto"):
                raise ValueError("仅开启建议或自动模式的本 Family Steward 可提议增员")
            proposal = _review(family, arguments["member_proposal"], actor)
            if set(proposal["request_message_ids"]) <= set(policy.get("handled", [])):
                raise ValueError("这组请求已经安排过新增成员，请重新核对分工")
            if set(proposal["request_message_ids"]) <= set(policy.get("declined", [])):
                raise ValueError("用户已拒绝本次增员建议")
            if not (owners.recovery_contact(family, lineage) or policy.get("contact")):
                raise ValueError("没有可接收增员通知的 Family 创建人")
            proposal["id"] = secrets.token_hex(12)
            if mode == "suggest":
                if not pending:
                    block = save({**policy, "proposal": proposal})
                elif pending != {**proposal, "id": pending["id"]}:
                    raise ValueError("已有建议待确认，请勿重复提议")
                _notify(lineage, block, actor, pending or proposal)
                proposal = None

        if proposal:
            from ..lineage import resident_nodes
            title = proposal["title"]
            if not permission_system.allows(actor, "CreateResident", {"lineage_id": lineage_id, "family_id": fid, "title": title}):
                raise PermissionError("没有创建成员权限")
            token = _JOIN.set(_Join(fid, policy, frozenset(family["members"]), proposal["request_message_ids"]))
            try:
                result = resident_nodes.create_lineage_resident(lineage_id, {
                    "family_id": fid, "title": title, "creation_key": f"family-expansion:{fid}:{proposal['id']}",
                    "initial_instructions": f"# {title}\n\n{proposal['responsibility']}\n",
                }, actor)
            finally:
                _JOIN.reset(token)
            rid = result["resident"]["resident_id"]
            block = facts.family_block(result["lineage"], fid)
            if rid not in facts.member_ids(block):
                raise ValueError("成员尚未加入目标 Family，请核对名册")
            if mode == "auto":
                _notify(lineage, block, actor, proposal, created=rid)
        return {"family_id": fid, "resource_id": family["resource_id"], "function_block": block}


def instruction(family):
    mode = family.get("member_expansion", {}).get("mode")
    authority = "删除、移出、合并、改职责等仍须遵守已有授权，缺少授权时须先请所有者确认。"
    if not mode:
        return "未设置成员自动扩展。不得自行开启或据此自动增员。按已有明确授权处理组织请求。" + authority

    rule = {
        "off": "关闭。仅允许用户手动创建。不得发起增员。",
        "suggest": "建议模式。主动提交建议，系统通知用户并等待用户确认后执行，不得代为确认。",
        "auto": "自动模式。仅新增本 Family 成员免逐次确认。系统自动创建、加入名册并通知用户。",
    }[mode]
    prefix = "成员自动扩展以当前设置为准，覆盖旧指南中的招募方式。" + rule + authority
    if mode == "off":
        return prefix
    if family["member_expansion"].get("proposal"):
        return prefix + "已有建议等待用户处理，不重复提议。"
    return prefix + (
        "周期回顾即使没有积压也要评估。用 GetConversation 读取门面近期已完成的用户请求，"
        "必要时用 ListMessages。只评估多次独立出现、具有长期分工价值的同类需求；"
        "一次新话题、同一任务追问、单纯繁忙或低置信度均不构成理由。"
        "用 GetLineage、GetResidentSummaries 核对全部直属成员职责，已有成员能承接就复用，不增员。"
        "确认有持续缺口时仅用 UpdateFamily(lineage_id,family_id,member_proposal)，"
        "member_proposal 包含 title、responsibility（可供新成员直接执行的职责）、reason（长期依据）、"
        "request_message_ids（同类门面用户请求 ID 列表，2 到 10 条）、member_gaps（逐个直属成员 ID 映射到不能承接的理由）。"
        "只提供职责和依据，不复制私人对话。不要另用 CreateResident、ForkResident 或直接加人。"
    )
