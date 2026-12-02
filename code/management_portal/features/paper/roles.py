"""Paper role declarations shared by the workbench and business history."""
DIRECT_CHAT_DISABLED_REASON = "此角色只处理论文页发起的任务，每次任务都从新的上下文开始。本页仅供查看记录，不能直接对话。"
BUILTIN = {"name": "paper", "title": "Paper", "path": "/paper", "description": "论文阅读、研究与评审工作台"}


ROLES = {
    "paper:collector": ("Paper Collector", "按本次研究方向收集、筛选并登记论文，保留来源和实际登记结果。"),
    "paper:registration-metadata": ("PDF 登记信息提取", "从本次 PDF 和来源提取登记字段，区分已证实信息与待核对信息。"),
    "paper:ccf": ("CCF 论文信息补全", "根据本次目录、论文来源和补全要求返回可追溯的论文信息。"),
    "paper:summary": ("简短论文摘要", "总结本次论文的核心问题、方法和结果，不捏造实验数据。"),
    "paper:deep-read": ("Deep Read", "深入分析本次论文的方法、假设、证据和局限，按指定产物协议完成。"),
    "paper:review": ("AI Review", "对本次论文开展有证据的评审，区分观察、推断和建议。"),
    "paper:exp": ("Experiment Extraction", "提取本次论文的实验设置、指标和结果，并保留原文依据。"),
    "paper:figure": ("Figure Explanation", "解释本次论文图表及其证据，区分图中事实和推断。若本次提供结构化生成结果协议则严格返回该结果，否则直接给出解释。"),
    "paper:figure-generation": ("Figure Generation / Editing", "按本次请求生成或编辑图片，保留真实图片产物，不将文字描述作为生成完成。"),
}


def definitions(role: str) -> list[dict[str, str]]:
    if role == "system:semantic-search":
        return [{"name": role, "title": "Portal 语义搜索", "prompt": "在本次已授权资源和查询范围内进行语义检索，严格遵守本次输出协议，不扩大资源访问范围。"}]
    if role not in ROLES:
        return []
    title, purpose = ROLES[role]
    return [{"name": role, "title": title, "context_policy": "fresh", "direct_chat_disabled_reason": DIRECT_CHAT_DISABLED_REASON, "prompt": purpose + " 每次输入是独立任务，论文和评审重点仅来自本次 prompt。内容生成与业务正式保存是不同状态，只有取得业务保存回执才能声明已正式保存。遵循本次明确提供的输出和提交协议；若约定由业务服务保存，只返回生成结果，不自行寻找或重复执行提交。未提供提交协议时直接交付请求的内容，未执行未被要求的业务保存不视为生成失败，也不得声称已保存。实际生成失败或明确要求的提交失败必须如实报告。"}]


def _workflow(role: str) -> dict:
    matches = definitions(role)
    if not matches:
        raise ValueError(f"未定义的 Paper 功能角色：{role}")
    # Direct-chat policy is a role declaration, not an Effect installation argument.
    return {key: value for key, value in matches[0].items() if key != "direct_chat_disabled_reason"}
