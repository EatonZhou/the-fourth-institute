"""Resident instructions (decision_d19b9909a674), executed by SocietyService."""
from __future__ import annotations

from ..configuration_contracts import CATEGORIES, PRESET_LABELS
from ..declarations import FIXED, ON_LINEAGE, PLACEMENT, ON_RESIDENT, InstructionDeclaration as D, On, P, R


def _d(name, decides, description, parameters=(), result=(), *, mutates=False, target=""):
    return D(name=name, category="resident", owner="lineage", description=description,
             parameters=tuple(parameters), result=tuple(result), mutates=mutates, target=target,
             decides=decides, discovery_group=("internal" if name in {
                 "RequestResidentSummaryRebuild", "GetResidentSummaryQueue", "ClaimResidentSummaryJobs",
                 "SubmitResidentSummary", "ReleaseResidentSummaryJob",
             } else "general"))


FORK_MODES = ("full", "compacted", "recent", "message")
WORK_SUMMARY_RESULT = (
    R("resident_id", description="摘要所属的 Resident"),
    R("summary", "object", "保存后的工作摘要（九个语义字段）"),
    R("revision", "integer", "内容有变化时加一"),
    R("source_versions", "object", "保存的门面汇总来源版本；成员摘要为空对象"),
    R("missing_message_ids", "array", "仍未被摘要覆盖的已登记轮次"),
    R("updated_at", description="摘要内容最近一次变化的时间"),
    R("writer_id", description="最近写入摘要内容的身份"),
)
# A Resident's prompt injection (decision_ef1d6c925955).
PROMPT_INJECTION_PARTS = {
    name: {"type": "string", "enum": list(choices), "description": f"{label}：{description}"}
    for name, (label, description, choices) in CATEGORIES.items()
}
REPORTING_PROPERTIES = {
    "initiative": {"type": "string", "enum": ["off", "low", "medium", "high"], "description": "主动汇报级别"},
    "quality": {"type": "string", "enum": ["low", "medium", "high"], "description": "汇报质量级别"},
}
SETTINGS_FIELDS = {
    "model": {"type": "string"},
    "backend_route_id": {"type": "string", "description": "仅 Model API：切换登记的 API 账号，从下一轮生效"},
    "reasoning_effort": {"type": "string"},
    "service_tier": {"type": "string", "description": "速度：空字符串为 Standard，priority 为 Fast；按目标 Provider 能力校验"},
    "permission_preset": {"type": "string"},
    "prompt_injection": {
        "type": "object",
        "description": "Prompt 注入：选一个预设，或改单个类别的时机（在所给预设或当前设置上修改，结果记为自定义；"
                       "与某个预设完全相同时记为该预设）。下一轮生效",
        "properties": {
            "preset": {"type": "string", "enum": list(PRESET_LABELS), "description": "预设"},
            "parts": {"type": "object", "description": "要改的类别及其时机", "properties": PROMPT_INJECTION_PARTS},
        },
    },
    "allow_subagents": {"type": "boolean"},
    "auto_merge": {"type": "boolean", "description": "新消息排队时自动合并所有可合并的等待消息，包括不同用户和 HATG 的消息，默认关闭"},
    "auto_inject": {"type": "boolean", "description": "普通新消息在可注入时优先加入当前工作，否则排队，默认关闭"},
    "allow_request_permission": {"type": "boolean", "description": "打开后该 Resident 在处理消息触发的工作期间可通过 RequestPermission 直接申请发送方此刻持有的权限；关闭时走问答卡片。默认开启。"},
    "account_selection": {"type": "string", "enum": ["auto", "fixed"], "description": "账号选择策略：auto 自动选择，fixed 固定当前账号；保存策略不立即切换已有 Session"},
    "auto_switch_on_quota": {"type": "boolean", "description": "自动账号切换总开关。新建和 fork 默认开启。"},
    "emergency_switch_on_quota": {"type": "boolean", "description": "同类型同模型账号不可用时，按本 Resident 的应急顺序换号。新建和 fork 默认关闭。"},
    "switch_on_quota_close": {"type": "boolean", "description": "额度暂停且仅有正在运行的任务时也准备换号。已有额度阻塞的排队输入由自动账号切换总开关控制。默认关闭。"},
    "quota_alert_percent": {"type": "integer", "minimum": 0, "maximum": 100},
    "quota_candidate_percent": {"type": "integer", "minimum": 0, "maximum": 100},
    "quota_account_order": {"type": "array", "items": {"type": "string"}},
    "quota_model_order": {"type": "array", "items": {"type": "object", "properties": {
        "kind": {"type": "string"}, "model": {"type": "string"}, "enabled": {"type": "boolean"}}, "required": ["kind", "model"]}},
    "emergency_switch_order": {"type": "array", "items": {"type": "string"}, "description": "本 Resident 允许的应急账号种类 ID，按使用顺序排列，默认空数组。"},
    "capability_config": {"type": "object", "description": "tools/skills 声明引用及 enabled/required；MCP 可带 capabilities。保存不调用模型或重建会话"},
    "agent_harness": {"type": "object"},
    "collaboration_mode": {"type": "string", "enum": ["default", "plan"]},
    "prompt_context": {"type": "object", "description": "业务系统提示及预置上下文；system_prompt/messages；Model API 可设置 history: {enabled, max_tokens}，未知字段拒绝"},
    "backend_options": {"type": "object", "description": "后端专用参数；按所选后端的契约严格校验"},
}
PROMPT_INJECTION_VIEW = R(
    "prompt_injection", "object",
    "Prompt 注入的读法：preset 当前预设（custom 为自定义）、preset_label、presets 可选预设 {id, label}、"
    "parts 每个类别 {id, label, description, choice, choices, placement}；placement 由 Provider 决定",
)
# A new Resident joins a Family only where it is made (decision_44cf587c1721).
FAMILY_TO_JOIN = P(
    "family_id",
    description="新 Resident 加入的 Family；在展开的 Family 中新建时填写。省略时，Family 成员或 steward 新建的 "
                "Resident 加入它们所在的 Family，其他调用者新建的不加入任何 Family",
)
FAMILY_JOINED = P("family_id", description="新 Resident 加入的 Family；没有加入时省略")
CREATED = (
    R("resident_id", description="新 Resident ID"),
    R("lineage_id", description="所在 Lineage"),
    FAMILY_JOINED,
)

def declarations(native_providers: tuple[str, ...]) -> tuple[D, ...]:
    return (
        _d('GetResidentTextInputSnapshot', ON_RESIDENT, '鉴权读取显式fresh文本的实际Resident配置与完整系统parts版本；不提交模型，不证明工具已禁用。',
           (R('resident_id', description='目标 Resident 的统一 ID'),
            R('text', description='待核验的非空 fresh 文本；只计算快照，不提交输入')),
           (R('settings_revision', description='当前设置的内容版本'),
            R('system_parts_revision', description='实际系统注入部分的内容版本'),
            R('backend', description='实际配置的执行后端'),
            R('account', 'object', '实际账号的非密钥配置快照'),
            R('settings', 'object', '受控文本输入所用的 Resident 设置')), target='resident_id'),
        _d("CreateResident", ON_LINEAGE, "创建一个新的 Resident 身份，并把它作为节点加入指定 Lineage。", (
            R("lineage_id", description="新 Resident 加入的 Lineage"),
            R("title", description="名称"),
            P("provider", description="执行后端；provider_api 使用 account_id 指定已登记的模型 API", enum=(*native_providers, "provider_api")),
            P("account_id", description="用于执行该 Resident 的已登记账号路线"),
            P("settings", "object", "初始运行设置，随创建一次提交", properties=SETTINGS_FIELDS),
            P("reporting", "object", "初始汇报策略，省略时使用 Resident 默认", properties=REPORTING_PROPERTIES),
            P("workspace_paths", "array", "额外绑定的工作目录", items={"type": "string"}),
            FAMILY_TO_JOIN,
            *PLACEMENT,
        ), CREATED, mutates=True, target="lineage_id"),
        _d("ForkResident", (On("lineage_id", "lineage"), On("source_resident_id", "resident"),
                            On("context_source_resident_id", "resident", optional=True)), "从来源 Resident Fork 出一个新 Resident，新 Resident 按选定方式继承来源的上下文。", (R("lineage_id", description="对象当前所属的源 Lineage"),
            R("source_resident_id", description="被 Fork 的来源 Resident"),
            P("fork_mode", description="上下文继承方式，默认 full", enum=FORK_MODES),
            P("recent_rounds", "integer", "fork_mode=recent 时必填，仅保留最近的这些轮次", minimum=1),
            P("context_source_resident_id", description="上下文来源，默认与 source_resident_id 相同"),
            P("message", "object", "fork_mode=message 时的历史截止点 {message_id}",
              properties={"message_id": {"type": "string"}}),
            P("title", description="新 Resident 名称"),
            P("provider", description="目标 Provider；省略时继承上下文来源的 Provider", enum=(*native_providers, "provider_api")),
            P("account_id", description="目标 Provider 的账号；同 Provider 默认继承来源账号，切换原生 Provider 使用目标默认账号，切换到 Model API 须指定账号"),
            P("settings", "object", "覆盖继承值的初始运行设置，随 Fork 一次提交", properties=SETTINGS_FIELDS),
            P("reporting", "object", "初始汇报策略，省略时复制来源", properties=REPORTING_PROPERTIES),
            FAMILY_TO_JOIN,
            *PLACEMENT,
        ), (
            R("resident_id", description="新 Resident ID"),
            R("lineage_id", description="新 Resident 所在的 Lineage"),
            R("inheritance_edge_id", description="记录来源的派生关系 ID"),
            FAMILY_JOINED,
        ), mutates=True, target="source_resident_id"),
        _d("PromoteSeed", ON_LINEAGE, "以 Seed 的候选 Fork 来源为基础 Fork 出一个待命的 Resident，候选 Fork 随之变成继承关系，并把 Seed 标记为已采纳；"
           "不发送任务，调用方随后用 DeliverMessage 把候选与用途交给新 Resident。", (R("lineage_id", description="对象当前所属的源 Lineage"),
            R("seed_id", description="要采纳的 Seed 节点"),
            P("title", description="默认使用 Seed 标题"),
            P("purpose", description="这次采纳的用途"),
        ), (
            R("resident_id", description="新 Resident ID"),
            R("inheritance_edge_id", description="新 Resident 与候选 Fork 来源之间的继承关系 ID"),
            P("candidate_path", description="候选 Markdown 的绝对路径；文件不存在时为空"),
        ), mutates=True, target="seed_id"),
        _d("ListAgentContextOptions", FIXED, "列出聊天引用选择器可用的共享 Skill 和 Agent。", result=(
            R("skills", "array", "可引用的共享和第三方 Skill，含 ID、名称、路径及说明"),
            R("agents", "array", "可引用的共享 Agent，含 ID、名称、路径及说明"),
        )),
        _d("GetResident", ON_RESIDENT, "读取 Resident 的基本信息。", (R("resident_id", description="要读取的 Resident"),), (
            R("resident", "object", "名称、所属 Lineage、Provider、头像、自有工作区与其他绑定的摘要"),
        ), target="resident_id"),
        _d("SearchResidents", FIXED, "按关键词查找调用者可以看到的 Resident，并说明调用者现在能否给它发消息。", (
            P("q", description="关键词：匹配 resident_id、名称或所在 Lineage 名称；省略时最近工作过的在前"),
            P("resident_ids", "array", "只在这些 Resident 中查找，结果按给出的顺序", items={"type": "string"}),
            P("can_send", "boolean", "只返回调用者现在能发消息的 Resident"),
            P("limit", "integer", "返回数量上限，默认 20", minimum=1, maximum=50),
        ), (
            R("residents", "array", "每项给出 resident_id、名称、所在 Lineage、can_send，以及不能发送时的原因 disabled_reason"),
        )),
        _d("UpdateResident", ON_LINEAGE, "修改 Resident 名称、说明或头像；改名同步它在 Lineage 中节点的显示名称。", (R("lineage_id", description="对象当前所属的源 Lineage"),
            R("resident_id", description="要修改的 Resident"), P("title", description="新名称"),
            P("description", description="Resident 说明，最多 8000 字符，空字符串清除"),
            P("avatar", "object", "{sprite_index: 0–41} 选择海洋头像，或 {upload_id} 使用 CreateUpload purpose=avatar 的已完成上传"),
        ), (
            R("resident", "object", "修改后的 Resident 基本信息，与 GetResident 的 resident 相同"),
        ), mutates=True, target="resident_id"),
        _d("GetResidentSummaries", (On("resident_ids", "resident"),), "批量读取 Resident 的累计摘要，供搜索、路由、工作查看和摘要维护共用。", (
            R("resident_ids", "array", "Resident ID 列表，个数不设上限", items={"type": "string"}),
            P("fields", "array", "只返回 summary 中的这些字段；列出 pending_requests 时才带待处理请求", items={"type": "string"}),
            P("include_maintenance", "boolean", "同时返回维护摘要所需的内容版本 revision、汇总来源 source_versions、"
              "漏写轮次 missing_message_ids、待归纳输入 pending_message_ids 与维护者 writer_id；尚无摘要的可见 Resident 也返回一项（revision 为 0），"
              "另有 layers（recent/phase/long_term）、maintenance（时间/轮次水位）、consolidation（due/level/总量/policy）"),
        ), (
            R("summaries", "array", "每项包含 resident_id、title、lineage_id、summary（当前重点、近期成果、负责范围、"
              "适合与不适合接收的任务等）、pending_requests、summary_updated_at 与 summary_stale；"
              "include_maintenance 时另有 revision、source_versions、missing_message_ids、pending_message_ids 与 writer_id；"
              "有适用且尚未等待投递的漏写提醒时，另有 reminder（message_id、content_parts），可直接作为 DeliverMessage.message"),
            R("unavailable_resident_ids", "array", "调用者看不到或尚无摘要的 Resident"),
        )),
        _d("RequestResidentSummaryRebuild", ON_RESIDENT, "请求完整重建独立 Resident 的累计摘要，由 Portal 职责 resident-summary 的承担者重写；Family 成员与门面使用各自维护者，不能全局重建。", (
            R("resident_id", description="要重建摘要的独立 Resident"), P("reason", description="重建原因，例如职责调整"),
        ), (
            R("resident_id", description="请求重建摘要的 Resident"), R("status", description="请求结果"),
        ), mutates=True, target="resident_id"),
        _d("GetResidentSummaryQueue", FIXED, "读取独立 Resident 摘要队列中各状态的份数，不含摘要与证据；定时入口据此决定"
           "是否唤醒 Portal 职责 resident-summary 的承担者。", (), (
            R("ready", "integer", "证据已整理好、可以认领的份数"),
            R("waiting", "integer", "还在等待读取对话的份数"),
            R("claimed", "integer", "已被认领、尚未提交的份数"),
            R("parked", "integer", "多次失败后搁置、等对话再变化的份数"),
        )),
        _d("ClaimResidentSummaryJobs", FIXED, "认领待写的独立 Resident 累计摘要（仅限 Portal 职责 resident-summary 的承担者）；Family 内部和门面不入队。"
           "每份认领有 30 分钟租约，到期未提交会退回队列。认领结果直接带上写作说明和每份的证据。", (
            P("renew_claim_ids", "array", "延长自己仍持有的这些认领的租约，本次只做续期", items={"type":"string"}),
            P("limit", "integer", "最多认领几份；省略时认领全部可认领的份数。证据总量过大时会少给", minimum=1),
        ), (
            R("renewed", "array", "续期时返回的 claim_id、resident_id 和 lease_until"),
            R("instructions", description="摘要写作规则，照此写作"),
            R("output_fields", "array", "提交的 summary 必须包含的字段"),
            R("summary_policy", "object", "total_chars 为各层各字段合计字符上限（默认 5000）；归纳重写，不累积细碎过程"),
            R("jobs", "array", "每项包含 claim_id、resident_id、title、lineage_id、mode（full 或 incremental）、reason、"
              "attempt、evidence_chars、lease_until，以及证据 input：mode、resident（元数据）、"
              "previous_summary（增量时的上一版）与 new_or_rebuild_context（已完成回合的对话证据）"),
            R("remaining_ready", "integer", "认领后仍可认领的份数"),
            R("waiting", "integer", "还在等待读取对话的份数"),
        ), mutates=True),
        _d("SubmitResidentSummary", FIXED, "提交一份已认领的独立 Resident 累计摘要（仅限认领者），与工作摘要共用内容和版本。Portal 记录提交者当前的模型与账号。", (
            R("claim_id", description="ClaimResidentSummaryJobs 返回的认领 ID"),
            R("summary", "object", "current_focus 与 branch_delta 为字符串；active_threads、durable_expertise、recent_results、"
              "primary_ownership、supporting_expertise、route_when、avoid_when 为短字符串数组"),
        ), (
            R("resident_id", description="摘要所属的 Resident"),
            R("mode", description="这份认领的写法：full 或 incremental"),
            R("generation", "integer", "该 Resident 摘要的新代数"),
            R("status", description="recorded"),
        ), mutates=True, target="claim_id"),
        _d("ReleaseResidentSummaryJob", FIXED, "放弃一份已认领的摘要并说明原因（仅限认领者），例如证据不足以写出摘要；"
           "它稍后重试，多次失败后搁置到对话再变化。", (
            R("claim_id", description="ClaimResidentSummaryJobs 返回的认领 ID"), R("reason", description="放弃原因"),
        ), (
            R("resident_id", description="被放弃的摘要所属的 Resident"), R("status", description="retry 或 parked"),
            R("attempts", "integer", "这份摘要累计被认领的次数，含本次"),
        ), mutates=True, target="claim_id"),
        _d("UpdateResidentWorkSummary", FIXED, "本人替换近期事实。各层各字段合计上限默认 5000 字符。省略 summary 表示仅登记覆盖轮次。", (
            R("resident_id", description="摘要所属的 Resident，必须是调用人"),
            P("summary", "object", "供工作查看、搜索和路由共用的九个语义字段"),
            R("message_ids", "array", "本次覆盖的本人输入 ID，至少 1 个，最多 128 个；输入须正在运行或已完成", items={"type": "string"}),
        ), WORK_SUMMARY_RESULT, mutates=True, target="resident_id"),
        _d("UpdateResidentSummaryConsolidation", FIXED, "本 Family Steward 归纳业务成员的阶段与长期摘要。", (
            R("resident_id", description="被归纳摘要的业务成员"),
            R("consolidation", "object", "phase 为阶段摘要，long_term 可同时替换长期层，consolidated_message_ids 登记已归纳输入，resolved_threads 可记录未决事项的处理结果"),
        ), WORK_SUMMARY_RESULT, mutates=True, target="resident_id"),
        _d("UpdateFacadeSummary", FIXED, "本 Family Steward 汇总门面摘要。", (
            R("resident_id", description="门面 Resident"),
            R("summary", "object", "九个语义字段组成的门面摘要"),
            R("source_versions", "object", "GetFacadeSummaryStatus 返回的来源版本"),
        ), WORK_SUMMARY_RESULT, mutates=True, target="resident_id"),
        _d("GetResidentSettings", ON_RESIDENT, "读取目标 Resident 的汇报策略、运行设置、Prompt 注入配置、能力和生效状态及各自版本。Family 门面的运行设置仅在可读取 Router 时返回。",
           (R("resident_id", description="要读取设置的 Resident"),
            P("include_model_history", "boolean", "列出最近 50 次模型参数变更前的配置和游标")), (
            P("model_history", "array", "该 Resident 可恢复的原生模型配置记录"),
            R("reporting", "object", "该 Resident 的汇报策略", properties=REPORTING_PROPERTIES),
            R("reporting_effective", "object", "汇报策略、来源及下一次输入生效信息"),
            R("reporting_revision", description="当前汇报版本，供 UpdateResidentReporting 比对"),
            R("runtime_settings_access", description="available 或 unavailable；不可读时运行设置为空"),
            R("runtime_settings_resident_id", description="实际运行设置目标；不可读时为空"),
            R("runtime_settings_revision", description="当前运行版本；不可读时为空"),
            R("settings_revision", description="与 runtime_settings_revision 相同"),
            R("always_provided_tools", "array", "始终提供的工具 ID 与名称"),
            R("missing_tool_refs", "array", "当前已删除的选中工具 ID"),
            R("settings", "object", "当前运行设置；service_tier 为速度：空字符串对应 Standard，priority 对应 Fast；按目标 Provider 能力校验"),
            R("quota_switch", "object", "额度切换的有效策略与只读状态"),
            R("application", "object", "逐项配置生效时机与交付观察"),
            PROMPT_INJECTION_VIEW,
        ), target="resident_id"),
        _d("UpdateResidentSettings", ON_RESIDENT, "修改明确指定的 Resident 的运行设置。Family 门面请改用其 Router ID。",
           (
            R("resident_id", description="要修改运行设置的实际 Resident"),
            P("expected_revision", description="读取时的 runtime_settings_revision，过期时拒绝保存"),
            R("changes", "object", "非空运行参数对象；参数仅放在 changes 内，不接受顶层平铺。汇报策略使用 UpdateResidentReporting 修改", properties={**SETTINGS_FIELDS,
                "restore_model_from_cursor": {"type": "integer", "description": "单独使用并提供 expected_revision，恢复指定变更之前的模型、强度和服务等级，不换账号。"}}),
        ), (
            R("runtime_settings_access", description="运行参数是否可读"),
            R("runtime_settings_resident_id", description="实际修改运行设置的 Resident"),
            R("runtime_settings_revision", description="保存后的运行版本"),
            R("settings_revision", description="与 runtime_settings_revision 相同"),
            R("always_provided_tools", "array", "始终提供的工具 ID 与名称"),
            R("missing_tool_refs", "array", "当前已删除的选中工具 ID"),
            R("settings", "object", "保存后的运行设置"),
            R("quota_switch", "object", "额度切换的有效策略与只读状态"),
            R("application", "object", "逐项生效状态与交付观察"),
            R("next_turn_fields", "array", "从下一轮才生效的字段"),
            PROMPT_INJECTION_VIEW,
        ), mutates=True, target="resident_id"),
        _d("UpdateResidentReporting", ON_RESIDENT, "修改指定 Resident 自身的汇报策略，从下一次输入生效。",
           (
            R("resident_id", description="要修改汇报策略的 Resident，门面可直接指定自身"),
            R("reporting", "object", "完整汇报策略，必须提供 initiative 和 quality", properties=REPORTING_PROPERTIES),
            P("expected_revision", description="读取时的 reporting_revision，过期时拒绝保存"),
        ), (
            R("resident_id", description="实际保存汇报策略的 Resident"),
            R("reporting", "object", "保存后的汇报策略", properties=REPORTING_PROPERTIES),
            R("reporting_effective", "object", "汇报策略、来源及下一次输入生效信息"),
            R("reporting_revision", description="保存后的汇报版本"),
            R("application", "object", "汇报策略的生效时机与交付观察"),
            R("next_turn_fields", "array", "本次修改中下一次输入生效的字段"),
        ), mutates=True, target="resident_id"),
        _d("GetPromptInjectionPreview", ON_RESIDENT, "预览 Resident 在某种轮次实际会带上的 Prompt 注入内容：每个部分是否发送、位置、字数和正文，"
           "以及拼好的系统提示和本轮消息（消息正文用占位文字）。", (
            R("resident_id", description="要预览的 Resident"),
            P("turn", description="first 为会话第一轮（默认），later 为之后的轮次，after_compaction 为上下文压缩后的第一轮",
              enum=("first", "later", "after_compaction")),
        ), (
            R("provider", description="Resident 当前的执行后端"), R("turn", description="预览的轮次"),
            R("preset", description="当前 Prompt 注入预设；custom 为自定义"),
            R("parts", "array", "每个注入部分 {id, label, timing, placement, sent, chars, content}"),
            R("system_prompt", description="这一轮 Provider 系统位置收到的 Portal 内容"),
            R("prompt", description="这一轮发给模型的消息"),
        ), target="resident_id"),
        _d("GetResidentInitialization", ON_RESIDENT, "读取创建及首轮前压缩状态；不读取输入正文。", (
            R("resident_id", description="要查看初始化状态的 Resident"),
        ), (
            R("resident_id", description="被查看的 Resident"),
            R("initialization_id", description="初始化尝试的 ID；没有恢复记录时为创建任务的执行 ID"),
            R("status", description="completed、running、failed、pending；无需首轮压缩时为 not_required"),
            R("phase", description="当前阶段，例如 prepare、complete；没有恢复记录时为 initialization"),
            R("error", description="status 为 failed 时的原因，其他状态为空"),
            R("queued_count", "integer", "等待初始化完成后执行的输入数"),
            R("source_session", "object", "继承的来源会话：provider、backend_route_id、backend_session_id、provider_session_ref、binding_id"),
            R("candidate_agent_id", description="恢复所用候选会话的 agent ID；没有时为空"),
            R("candidate_binding_id", description="候选会话的绑定 ID；没有时为空"),
            R("execution_ids", "object", "各步骤的执行 ID，例如 {create, compact}"),
        ), target="resident_id"),
        _d("RetryResidentInitialization", ON_RESIDENT, "恢复创建或首轮前压缩；复用在途工作，未知原生结果使用独立候选会话，不重发业务输入。", (
            R("resident_id", description="初始化未完成、要恢复的 Resident"),
            P("expected_initialization_id", description="确认 credits 时必填：刚读取的初始化尝试 ID；状态变化后须重新确认"),
            P("credits_consent", "object", "仅人类：{account_id:本次目标稳定账号ID,confirmed:true}；须有幂等键，仅授权本次初始化及其目标Session，不重发业务输入，不继承给后续会话"),
        ), (
            R("resident_id", description="被恢复的 Resident"),
            R("initialization_id", description="恢复后的初始化尝试 ID"),
            R("status", description="恢复后的状态：completed、running、failed、pending 或 not_required"),
            R("phase", description="恢复后的当前阶段"),
            R("candidate_agent_id", description="恢复所用候选会话的 agent ID；没有时为空"),
            R("candidate_binding_id", description="候选会话的绑定 ID；没有时为空"),
        ), mutates=True, target="resident_id"),
        _d("RestartSession", ON_RESIDENT, "等当前轮结束后重启或切换 Resident 后端或账号，保留上下文；保存配置不调用模型，首条新消息交付历史。", (
            R("resident_id", description="要切换的 Resident"),
            P("provider", description="目标 Provider；省略时保持当前 Provider", enum=(*native_providers, "provider_api")),
            P("account_id", description="固定目标 Provider 账号；按额度自动选择时省略"),
            P("retiring_account_id", description="仅用于自动迁移：源账号必须仍是此账号，可在删除前主动迁移"),
            P("auto_recover_account", "boolean", "为阻塞的 Resident 自动选择可用账号并保留上下文；不改变日常选号策略，不能同时指定目标"),
            P("account_selection", description="原生后端账号策略：auto 按目标模型和额度选账号，不能同时指定 account_id；fixed 固定账号", enum=("auto", "fixed")),
            P("model", description="目标账号支持的模型；同Provider省略保持当前模型，跨Provider须明确选择"),
            P("reasoning_effort", description="目标模型支持的推理强度"),
            P("collaboration_mode", description="目标原生会话的协作模式；切换成功后生效", enum=("default", "plan")),
            P("service_tier", description="目标模型的服务等级；空字符串使用默认等级"),
            P("permission_preset", description="目标 Provider 的权限预设；切换成功后生效"),
            P("prompt_context", "object", "仅 Model API：固定上下文和 history 设置"),
            P("backend_options", "object", "仅 Model API：协议参数、超时和重试"),
        ), (
            R("restart_id", description="本次重启 ID。GetSessionRestart 只按 resident_id 查询；CancelSessionRestart 传 resident_id 和此 ID"),
            R("status", description="当前进度"),
            P("operation_id", description="稳定操作ID；相同账号无操作时为空"),
            P("operation", description="switch_account 或 restart"),
            P("phase", description="等待当前轮次、配置完成或终态；历史回执保留原阶段"),
            P("context_result", description="pending_first_input 表示首条新消息时交接；unchanged 表示无变更；历史回执保留原值"),
            P("actual_binding", "object", "当前实际使用的绑定；失败时保留原绑定"),
        ), mutates=True, target="resident_id"),
        _d("GetSessionRestart", ON_RESIDENT, "按 Resident 读取最近的会话重启、账号切换或等待清空上下文操作。", (R("resident_id", description="要查看的 Resident"),), (
            P("restart_id", description="最近的会话操作 ID，用于核对回执或取消等待；无操作时为空"),
            R("status", description="accepted、cancelling、completed、failed 或 cancelled；从未重启时为 none"),
            P("source_session", "object", "原会话：provider、account_id、has_session、backend_session_id 等"),
            P("target_session", "object", "目标 {provider, account_id}；从未重启时为空"),
            P("operation_id", description="最近一次操作的稳定ID"),
            P("operation", description="switch_account、restart 或 clear_context"),
            P("phase", description="操作当前阶段"),
            P("context_result", description="当前上下文处理结果；没有观察时为空"),
            P("actual_binding", "object", "当前实际绑定，独立于操作原始source/target"),
            P("cleanup_pending", "boolean", "已提交清空边界后仍在归档和释放旧会话时为 true"),
        ), target="resident_id"),
        _d("CancelSessionRestart", ON_RESIDENT, "取消等待中的会话操作，保留原会话。取消等待清空仍须有 ClearContext 管理权限。", (
            R("resident_id", description="会话操作所属 Resident"),
            R("restart_id", description="取 RestartSession 或 CreateContextReset 返回的 restart_id"),
        ), (R("restart_id", description="被取消的重启"),
            R("status", description="cancelling 正在取消，或 cancelled 已取消"),), mutates=True, target="resident_id"),
        _d("BindWorkspace", ON_RESIDENT, "为 Resident 绑定一个已存在的工作目录。", (
            R("resident_id", description="要绑定目录的 Resident"),
            R("path", description="已存在的绝对路径", max_length=4096),
            P("purpose", description="目录用于什么工作"),
        ), (
            R("binding", "object", "绑定记录，包括工作区 ID 和规范路径"),
        ), mutates=True, target="resident_id"),
        D(name="UnbindWorkspace", category="resident", owner="lineage", decides=ON_RESIDENT,
          description="解除 Resident 与一个工作目录之间的绑定。",
          parameters=(R("resident_id", description="要解除绑定的 Resident"), R("workspace_id", description="要解除绑定的 Workspace")),
          result=(R("bindings", "array", "解除后的绑定列表"),),
          mutates=True, target="resident_id"),
    )
