---
kb_id: decision_a64b3ea2c3c5
type: decision
project: AI员工
created_at: '2026-10-19'
version:
  number: 43
  created_at: "2026-10-19"
  created_by:
    user: ""
    agent: "resident_4b1da6140cf2"
  updated_at: "2026-12-01T13:28:37Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 8
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/family/maintenance.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/family/low_quota.py
  related:
  - decision_44cf587c1721
  - decision_89b9df038a95
  - decision_d19b9909a674
  - decision_c47a13e8b962
  - decision_15f7df737ed5
  - plan_2a5bca6bf011
  supersedes: []
  derived_from:
  - decision_44cf587c1721
metaness: 3
---
# Family 运行维护：记忆、队列与故障恢复

Family 的基础可用性由平台监督，Steward 处理需要判断的组织问题；Router 负责选人。巡检读取状态，只有确有待办才派发精简任务。成员的局部故障不等于整个 Family 不可用。

[Family 主文](/resource/knowledge?item=decision_44cf587c1721) 定义成员与生命周期；[角色工作流](/resource/knowledge?item=decision_89b9df038a95) 列出实际 Event、Route、Effect、阈值及 prompt。本文定义任务交给 Steward 后应如何处理、哪些状态由平台负责，以及当前保障的边界。

## 工作记忆

**业务成员写近期事实，Steward 做阶段和长期归纳。** 仅业务成员通过 UpdateResidentWorkSummary 维护自己的近期层；Router 和 Steward 均不维护自身工作摘要，不参与自身摘要覆盖检查、提醒和归纳。本 Family Steward 消费已读取的近期事实，用 `UpdateResidentSummaryConsolidation` 替换阶段及必要时长期层。归纳保留有效职责、成果、未解决事项和资料入口，省略已经被结论覆盖的过程。项目级长期记录独立增量保存。

[Resident ISA](/resource/knowledge?item=decision_d19b9909a674) 唯一定义摘要字段、时间层、总字符预算、归纳阈值、revision、覆盖登记与提交冲突协议。各层合计受总预算约束；未决承诺、阻塞和重要约束不能因时间久而消失。信息取舍交给 Agent，不能通过删除未决事项来凑预算。

业务成员成功完成事件检查原输入是否已经登记覆盖。遗漏时以稳定消息 ID 合并一条 attach_to_next 提醒，挂到该成员下次工作；失败、取消、纯维护及提醒自身不形成循环。已有摘要且确无新增时可以只登记已检查的输入，不改内容版本。Steward 忙碌时推迟归纳，由小时检查补偿。

同一稳定消息 ID 的投递以首次受理的消息为准。Family 的 Effect 以门面身份用 `DeliverMessage` 向 Steward 投递任务，消息 ID 与业务关联由事件和材料确定；再次投递同一 ID 返回原受理回执，不因调用者、模板或事实顺序变化改写消息，不重开已完成、失败或取消的输入。同 ID 带不同目标、正文或关联时按 `DeliverMessage` 的身份冲突规则拒绝。消息内容与输入状态由原受理领域维护，投递不构成第二个执行队列。

小时 Effect 先检查 Steward 空闲且无排队，再读取 `GetFacadeSummaryInputs` 的概览。有成员到期归纳或门面来源变化时，按当前 Steward 的受理事实决定是否投递。消息 ID 由材料（成员与门面的来源版本、到期待办及其输入）决定，同批材料跨小时复用。已受理、完成、失败或被停止的同批任务保留原状态并跳过重复投递。只有消息而缺受理证据，或作者、目标与摘要任务不符时，报告冲突。投递失败时仅复读同一批次的受理证据一次。若同一 ID 已由当前 Steward 受理则结束，其余情况保留失败和投递回执。新批沿小时连线的独立上下文策略首次受理。Steward 先处理到期层，再以 `source_versions` 更新门面。私人 Family 维护成员时间层但不做小时门面汇总。嵌套 Family 外层只读取内层门面投影。

摘要维护是本 Family 的内部工作。系统生成的 `summary_check`（业务成员 `resident.work_finished`）以及 `summary_rollup`／`memory_rollup`（`time.reached`）以所属 Family 的门面为调用主体向 Steward 投递 summary 任务，不沿用完成事件中的外部发起者。投递只接受本门面、Steward 目标和材料生成的稳定消息 ID，所属门面必须仍在同一 Lineage、同一 Family 担任门面。普通工作流、其他组件和外部直接调用不获得这项能力，仍按原调用主体校验权限。投递经过正常 ISA 权限、受理幂等和取消检查；Effect 回执记录本次实际调用主体，原事件的发起者审计不变。失败流程保留历史记录，后续成员完成或小时检查按当前材料补查。

工作查看、搜索与路由使用同一份时间层投影。Family 内摘要不由全局 Summary Resident 续写；后者只维护独立 Resident。加入 Family 撤销全局写作认领；移出保留内容与版本，由全局写作者从已有内容续写。归属和版本在认领、证据读取与提交时复核。

## 门面汇总与简报兼容

只保留每小时的按需 summary 检查；移除门面累计 20 个输入的自动 progress Effect 与 Route。小时任务先归纳到期业务成员，再在来源变化时更新门面，不另发重复简报。这样也能覆盖自主工作、低消息量 Family 的到期归纳。归纳只因新工作或容量到期，团队停工后小时检查不再派发。

门面摘要概述成果、进行中事项和阻塞，缺失资料明确标记，不把待办写成完成。它不向全体成员发送 info；确有成员需要行动时才定向通知。

门面摘要由 Steward 在 summary 任务中直接用 `UpdateFacadeSummary` 写入，门面摘要遵守 Resident 摘要领域的各层各字段合计字符上限（`summary_policy.total_chars`，默认 5000），带 `GetFacadeSummaryInputs` 返回的 `source_versions`；同内容重试不重复写入，也不向成员群发。

## 组织回顾

普通 Family 在共享状态中为每个业务成员保存活动水位和已回顾水位。成员 `resident.work_finished` 事件到达时，`review_activity` 脚本核验并登记活动，不启动模型。主体必须为当前直属业务成员，持久输入状态为 completed，消息为 user 且非 info、business_ref 非 `duty/`。事件时间戳不作完成证明；水位使用 Conversation 为该输入首次 completed 状态保存的持久事件 cursor 与输入 ID 排序，每个成员只前进、不回退；时钟回拨或同输入终态元数据更新不改变完成顺序。重复或乱序旧事件不产生新的回顾，工具调用及维护工作不参与。成员退出后保留此前合法登记、尚未回顾的活动；退出之后到达的新登记仍按当前名册跳过。

原 periodic_review 定时事件和 review_interval_seconds 保留，普通 Family 默认一天。到点由 `notify_periodic_review_task` 脚本逐成员比较活动水位与已回顾水位：无未回顾活动则结束，不读角色运行态或启动模型；有活动时再确认门面开放、Steward 空闲且无排队。忙碌、排队、未知运行态由下一次定时检查补偿，不改接单或另投提示词。

满足条件时，脚本以当时的活动水位快照确定稳定消息 ID，以门面身份向当前 Steward 投递 review 任务；`DeliverMessage` 受理后，脚本把已回顾水位推进到该快照，投递期间新增的活动留在活动水位中。投递失败时不推进已回顾水位，重试使用相同消息 ID。检查不持有跨运行态读取或消息受理的锁，不延迟 intake 提交。

投递已受理而水位尚未推进时中断，重试沿相同消息 ID 得到原受理回执，再推进已回顾水位；即使 Steward 已更换或自身任务已排队、运行也可收尾。已 failed/cancelled/completed 的同材料任务不重开。水位推进表示回顾已受理，不表示 Steward 已完成组织判断。Steward 已变更而原消息尚未受理时，以新 Steward 为目标重算快照与消息 ID，不把同一消息 ID 投给另一角色。

只有生成的 review_activity 完成记录 Effect 和 notify_periodic_review_task 定时门控 Effect，可在同 Lineage、同 Family 的准确参数及事件形态下使用本门面调用身份。普通 workflow 不借用该身份；原事件的外部发起者不传为新维护任务的权限主体。

已有 Family 通过生成结构同步这两个脚本，保留 timer/route ID、已编辑回顾间隔及 review guide/prompt，并包含成员完成记录 Route；用户 workflow:* 和指定定时业务不变。个人助手维持独立的原对话活动机制，不宣称已具备本节的水位与消息 ID 保障。

## 队列与通信整理

队列事件请求一次评估，**不自动招募**。事件阈值、从未超限到超限的触发语义及传入指标见角色工作流；指标只是触发时观测，不能替代当前 Mailbox。

Steward 的处理顺序：

1. 读取 GetMailbox、ListResidentStates，区分重复请求、可一起处理的同一事项、依赖等待、短暂忙碌与职责过宽。
2. 在权限允许时用 MergeMailboxItems、MoveMailboxItems 整理尚未执行的相关请求。保留原作者、原文、独立诉求和取消语义；已领取输入不变，info 不参与合并。合并减少轮次，不表示实际工作量消失，也不能为降低队列数字撤销有效请求。
3. 重读整理后的 Mailbox，按剩余工作量、可并行性、既有职责和交接成本决定串行、分流或增员。维持串行也是有效结果，摘要中保留依据，必要时安排复查。
4. 新成员通过 CreateResident/ForkResident 与 UpdateFamily 的归属契约加入；门面原请求用 RelayMessage 的改派协议转交，其他输入明确交接，避免重复执行。私人 Family 的组织变更须经所有者确认。

Mailbox 操作和授权由 [Mailbox Design](/resource/knowledge?item=decision_15f7df737ed5) 定义，整理不会扩大原发送者权限。

对反复发送无行动价值消息的成员，Steward 可依据具体事例定向提醒：日常进展写摘要或共享产物；获取必要信息、重要运行影响、交接和约定完成流程才需要通知。没有新情况不重复催告，不广播批评，不要求逐条确认。

## 原输入恢复

### 门面路由失败的定向恢复

门面尚未转交、原请求处于 failed 时，修复失败原因后，通过 `DeliverMessage` 向同一门面发送正文仅为 `continue`、`message.quote.message_id` 指向原请求的恢复命令。本 Family Steward 应明确引用目标；原发送者或能管理门面的主体也可使用该入口。无引用的 continue 只选择发送者自己的请求，存在多个候选时要求明确引用，不批量恢复历史失败业务。

恢复命令是控制输入，不替换业务输入：原消息 ID、作者、正文和附件保持不变，平台保存恢复意图，以控制输入 ID 形成一次独立的路由 occurrence，再重新开放原请求。重放同一控制输入只补完已保存意图；原请求已排队、运行或完成时只观察结果，不另起执行。已经转交且失败的请求沿当前承接关系恢复成员原输入，仍受检查点与权限约束。

重新开放后的转交若被 PermissionError 明确拒绝，只有结果确定为 not_committed、没有成员消息或持久队列的受理事实、没有已提交转交回执，且原请求仍为 queued 时，才把本次路由尝试收尾为 failed，并记录本次恢复意图及错误。先前失败回执与本次失败分别保留，不让原请求假停留在 routing，也不把恢复命令受理称为业务完成。未知 RuntimeError 或提交结果未知时保留原幂等恢复意图供续办；取消、已受理和已提交事实优先，旧失败不得覆盖新的恢复尝试。

取消优先于恢复：原请求或当前成员副本已取消时，continue 只展示取消状态，不重新入队。保存恢复意图后发生撤回，中断续跑也不得重开或再派发路由。恢复命令自身被取消后不得继续处理。取消后的新业务意图须另行明确提交。

`RelayMessage` 负责当前有效请求的转交；门面上状态为 failed 的原请求用 `RequeueMessage` 放回 queued，重新触发路由，再由 Router 流程或 Steward 调用 `RelayMessage`。重开保持原消息 ID、作者、时间、正文和附件，已取消的请求不重开，已有承接者的请求保持现状。恢复进入 routing／queued／running 只表示工作已继续，只有原请求关联的实际执行完成及真实回复才能证明成功；修复回执本身不构成业务完成。

### 成员执行与 Session 恢复

恢复使用原消息 ID、原文、发送者与已保存的输出，不发送替代任务。会话操作成功只表明会话配置已提交。根据原输入的真实终态决定是否用 `RequeueMessage` 显式恢复；取消迁移、初始化失败、明确停止、已经完成或已排队的输入不得重复放回。用户取消本次失败恢复的选择持久保存。详细迁移、接单持有与取消协议由 [Session 重启 Design](/resource/knowledge?item=decision_c47a13e8b962) 定义。

已确认 Provider 返回用量限制时，先核对原失败输入及实际账号。执行者显式开启故障切换并符合恢复条件时，恢复 owner 才选择已登记的兼容账号；按原重启意图、上下文策略和结果回读继续。人工处理仍按权限显式 RestartSession 或 RequeueMessage。

后台按恢复周期复查符合条件的真实失败输入。网络尚未恢复时不消耗恢复次数。账号样本刷新不能清除 Provider 已返回的用量限制；按已授权的切换或显式重试继续原输入。后台恢复保留持久次数限制，显式操作不重置计数。

### 既有组织成果归档

对于未转交、路由失败的原请求，若本 Family Steward 的 route_review 输入已经完成原组织目标，授权恢复者调用 `ResolveRelayedRequest(resident_id, message_id, review_message_id, reason)`。允许本 Family Steward 或具门面管理权的主体；原作者权限不自动扩展为归档权。

领域读取持久消息和输入回执，校验复核来源为本门面、本 Family 当前 Steward、原请求之后的输入，且不可变 business_ref 绑定同一原请求。旧版 `duty/family-route_review` 仅接受本门面签发的存储输入中唯一 JSON facts 对象，精确匹配 facade、lineage_id、family_id、message_id；不能用调用者提交的文本或任意完成消息代替来源。新派发使用 `family-review/<facade>/message/<原ID>`，不解析 prompt 取关联。

复核输入必须 completed，并有属于该输入、由 Steward 实际写出的 agent 回复。调用者在 reason 中审计说明成果如何满足组织请求；平台校验来源和终态，不替代对成果含义的判断。取消、仍排队／运行、其他承接关系、未完成或无回复的来源、跨 Family／不相关来源均拒绝。同一来源重复归档幂等，不创建或执行新任务。

归档只在 Family 的原请求关联账本保存真实来源、操作者、理由、时间、回复 ID 和原失败回执。原消息 ID、作者、时间、正文及原失败回执保持不变；GetInputState/GetMessage 沿已有回复投影展示既有完成成果。`recovery_check` 脚本复查时把原 incident 记为 resolved，包括先前的 missing_creator；不得从 Resident 创建链推造人类创立者。归档不自动填写 human_familizer_id，不把修复轮次“受理”当业务完成。

## 持续监督与关闭接单

成员、Router、Steward 的失败信号和路由链失败信号进入 `recovery_check` 脚本；每分钟机械复查及 Steward 完成事件核对当前状态。登记按原门面请求定位，没有门面请求时按 Resident 与消息 ID 定位，故障键与未完成通知记在共享状态中。延迟事件对应的输入已经完成就结案；改派后跟随现接手者，历史 failed/continue 副本不再次执行。

成员消息到达时检查接单阻塞；周期检查当前队列，覆盖消息到达后才关闭或事件漏送。每个关闭成员取一个有效阻塞输入，同一 Family 合并为一条未完成修复请求。已准入且未因关闭而挂起的活动工作不误报。

获授权重新开放接单时，Steward 可用 SetIntakeOpen 恢复成员，必要时修复 Session、代码缺陷或对外求助。原队列位置和身份保留，不额外投递。排队、运行和重新路由只是等待结果，**原输入完成才算恢复成功**。

同一 Family 同时只保留一条未完成恢复请求，通知意图与幂等 ID 先持久化，中断后续投同一条。Steward 连续三轮修复结束而原任务仍未解决时升级；第三轮还在排队或运行不提前算用尽。取消停止跟进，已删除成员不自动重建。

门面关闭时暂停 Family 自维护。门面开放后，角色可用性脚本读取 Router 和 Steward 的持久接单状态；发现 Closed 就报告暂停，保留人工关闭、阈值关闭和生命周期持有。既有运行、取消、停止和已受理请求沿各自身份处理。

Steward 自己失败、收不到恢复任务、恢复后仍不能接单，或 Steward 用 CreateNotification 把无法继续的原因报告给实际创建人时，视为已升级。故障与当前状态保留，后续完成仍可结案。

## 接单状态与实际失败恢复

业务成员、Router、Steward 以持久 intake 接单。Family 的转交检查读取归属、生命周期和 intake。Scheduler 按容量、间隔、绑定和租约派发。只有 Society 的账号观察任务可以根据有效阈值写入带额度来源的 Close；未知、陈旧、停采或账号消失只允许释放该来源的 Close。人工 Close 须经有权主体重新开放。

**门面的人工额度放行覆盖 Router 与 Steward。** 有人在门面上人工打开接单时记录的额度放行（`quota_reserve_override`），平台将这项未带 Session credits_scope 的门面放行同步给本 Family 的 Router 和 Steward：每个角色以自己的 binding（`resident:<角色 ID>`）和递增的 revision 写入同一份三字段放行，并交给 Execution Scheduler；门面停用放行时同样同步为停用。门面没有放行记录时不改动角色自己的设置。同步发生在平台每次维护角色接单时，Family 暂停期间也照常同步。

转交、准备、领取和角色维护均不因账号观察启动预防迁移、等待安全备用账号或新建额度问题卡。已经发出的历史问题仍由原问答 owner 核对门面管理权、原问题与持久回答；按原选择记回执，credits 选择仅在原授权范围生效，回答不进入 Router 的业务队列。

业务受理保留实际账号配置、权限、Session 和生命周期约束。真实账号缺失、权限拒绝、初始化失败或 Provider 拒绝分别保留来源与故障。已提交的重启及迁移事务仍由 Restart 领域沿原意图、目标、上下文策略和幂等身份恢复；保留原始发送者、源账号、已试目标、失败回执和已受理执行。传输结果不明时核实原操作，禁止以样本刷新、旧 account_wait 或迁移账本重新派单。

Family 的既有配置、历史策略与已提交操作继续可读。待执行输入和转交均不触发额度迁移。真实 Provider 用量失败的恢复按实际执行者的有效设置办理；人工暂停、取消、已完成输入和已开始的生命周期操作保留各自语义。

### 门面统一切换入口

门面没有模型 Session。额度切换的实际目标始终是承接原消息的业务成员、Router 或 Steward。门面按尚未完成的输入、转交记录与角色工作关联投影实际阻塞者；多条请求分别保留目标，不把任意后台成员当成当前请求的阻塞者。嵌套门面沿已建立的转交链定位内层执行者。

门面按真实承接关系展示执行者的持久接单状态及有权查看的恢复信息。真实 Provider 用量错误可进入原失败恢复流程；手动选择账号仍使用目标执行者的管理权限。读取或展示状态不改变原输入与转交关系。

### 账号种类优先级

门面 Menu → Settings 在自动转组开关下提供可展开的“账号种类优先级”；Family Function Block 使用同一编辑器。列表只含订阅种类；服务账号和 API 种类列在下方，用户点“允许自动切换”后才加入列表参与排序，“不再允许”将其移出。上下移动后保存，取消不写入；恢复默认需要保存确认。通过 UpdateFamily(auto_migrate_priority=[...]) 保存到本 Family，空数组表示跟随站点 default.backend_priority；保留非空数组的既有自定义排序；列入数组的非订阅种类就是用户的明确允许。此处保存的 Family 配置保有原归属。真实失败恢复按执行者显式开关和有效候选顺序办理，路由和执行前均不据此选备用账号。

Execution 的 ListProviderAccounts 为可执行 Agent 账号提供 migration_type（id、label、default_priority）。订阅按 Provider 分组，API 接入按 Provider＋Model API 身份分组，服务账号单独分组。Claude Code 订阅和 Claude Code＋DeepSeek API 因而属于不同种类；不能用 harness 相同推导为同类。相同 Provider 绑定同一个 Model API 的多个账号属于同类。未接入的已保存种类保留，不自动删除配置。

实际失败的恢复由执行者的显式策略确定同类匹配或允许的后端顺序，遵守模型兼容、计费范围、可用容量和已试目标；未列入的跨类计费目标不得从编辑器草稿推定。普通账号选择以当前绑定、负载与稳定账号身份排序。已经开始的迁移沿原幂等意图完成。

保存使用当前 Lineage revision，并核对编辑时的原排序；冲突保留草稿，不覆盖其他人的顺序。管理入口共用同一份 Family 配置。实际失败恢复读取执行者的策略。

## 升级、显示与保障边界

已确认的故障需要升级或恢复用尽时，平台记录诊断并通知 Family 的实际真人创建人 human_familizer_id。持续角色故障不把最近发言者、owner 或 Project 管理员当作创建人。缺少创建人时保留待升级状态并显示缺失，不能声称已经通知；普通业务需要人类决定时，先追溯本次工作的真人发起人，缺少时再用创建人。

门面转交只处理请求归属与投递。遇到历史额度复核时，沿同一原请求和目标重试，保留原观测和已提交回执。取消、成员名册、附件授权和幂等规则继续约束投递。角色健康合并真实 Session 绑定、接单状态及迁移和恢复记录，并独立显示缺失角色、执行服务不可达与缺少联系人。

平台保障包括接单监督、原请求的转交与恢复回读和恢复通知。自动恢复以有效账号、可迁移工作和可用恢复入口为条件；条件不满足时保留故障与待处理事项。后续扩展由 [自维护补强计划](/resource/knowledge?item=plan_2a5bca6bf011) 定义。

Execution 拥有额度观测、容量与租约事实；Society 拥有接单转换；Restart/lifecycle 拥有迁移和临时接单关闭；Family 监督负责串联事实、保留原请求及升级。Steward 保存原因判断与组织决定，不另建轮询器或迁移执行器。平台运行保护不因用户删除某个角色任务模板而关闭。
