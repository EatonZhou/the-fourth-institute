"""Family-owned opt-in recruitment. Steward judges fit, the domain checks its mandate."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass

from management_common.actor_identity import canonical_actor_id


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
