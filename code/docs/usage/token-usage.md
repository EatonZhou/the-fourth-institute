# Execution usage 的增量记账与归因边界

## 规范

Codex、Claude 的重置原因根据保留的账号查询日志推定。正常重置要求前后有效读数跨过原生计划终点、额度回升且终点推进；非计划时段额度回升且可用卡减一、完整卡片列表显示同一张卡在有效期内消失，或同一多次权益的剩余次数减一时，推定主动用卡。回升无需达到 100%，避免漏掉恢复后立即消耗的情况。卡片明细缺失或数量减少无法排除到期时，不确认用卡。统一重置要求异常回升、已知卡数量、完整卡片集合及各权益剩余次数不变（零卡可直接确认不变），并有时间、账号和窗口范围适用的公告佐证。公告接受两级证据：已核验官方原文（official_verified），或来自可信名单内的第三方记录（有上游原文链接为 third_party_with_original_links；明确报告但无官方公告为 trusted_third_party_report）。第三方证据必须同时满足账号日志和卡片不变条件，标注为推定，保留原文未独立核验、适用范围文字未机器核验的限制。同一变化同时匹配两级公告时优先采用已核验来源。未知卡数量不当作不变。

重置分类保留观察变化区间、计划终点、前后额度、卡数差、卡片依据、公告 ID 与观察记录 ID；不填造精确实际重置时间。原生观察时间相同的缓存副本只算一次，冲突读数中断判断。未能归因的回升保留 unknown。异常回升所影响的周周期退出容量拟合，不能将中途补充的额度当作自然周完整容量。

订阅档位和额度的获取周期统一遵循 [执行账号规范](../accounts/execution-accounts.md)：每日采集原生 tier。额度查询按账号的自动或手动策略触发，复用旧缓存不计为新观察。

每日离线 usage 统计与档位采集、reset 卡提醒共用一个触发入口，采用增量检查点处理原生历史与已有额度观察，不为统计额外查询上游额度或启动模型回合。统计应保留去重、来源、覆盖缺口和周额度归因证据；可信连续下降段的缓存合并必须可无损还原，跨重置、回升或身份变化断段。报告成功产出与完整周额度审计分别判断。摘要必须分别报告已识别周窗口数、窗口状态、可用于完整容量测量的周期数与重置边界证据缺口；不能用 measured 周期数为零推断没有周重置时间。重置终点变化不能单独证明发生重置，多额度组缺少原生模型映射时不猜测分配 token。

### token 来源的权威性分层

原生响应保存的 usage 是“该条已留存记录报告了多少 token”的直接证据。统计必须分别说明数量、记录时间、请求身份、执行账号和历史覆盖的可信范围；原生日志核对通过不等于厂商账单、订阅额度扣减或完整历史已验证。账号目录登记只证明当前来源位置，不能单独证明历史每个请求实际使用的账号。订阅 / Credits / 未知的归因须另有原生路由或扣费证据，证据不足保留未知。

Codex Tier 时间线按证据强弱合并：官方 paid 历史与官方当前订阅先共同重建月度权益，再由原生 `plan_type` 观测补空白。每笔 paid 保证一个自然月；同档续费不能缩短旧权益，月内升级立即截断旧档并重新计一个月，低档证据不能替换未到期的高档权益。`GetProviderUsageEvents` 的首条保留事件只证明账号最迟已在该时刻接入 Portal，不等于付款或账号创建时间；`zero` 至 `five` 的正式登记是晚于既有 usage 的迁移批次，不能当作接入日。没有 paid 历史的 `zero/two/three/five` 再使用最低优先级的用户确认区间：`zero` 按原生节点依次补 Plus、Pro Lite、Pro，续费日映射为 23；`two` 在原生 Plus 后按排除法把 26 日作为切换到 Pro 的日级边界；`three` 以 7 日接入和当前订阅支持 Pro、续费日 07；`five` 只确认从首条保留事件起基本为 Pro 200。弱区间不得覆盖官方或原生观测，也不得延伸到 raw 快照截止时间之后。

历史记录不全区间与当前新增日志分开评价。不能因当前解析通过而追认历史完整，也不能把本轮样本最早时间当作统一可信起点。每个账号的覆盖起止、丢失、导入、轮转及解析版本应分别核验；没有连续证据时不声称覆盖完整。

输入总量包含缓存读取和缓存写入时，缓存读取量是输入的子集；已包含的推理量同样不得再加一次。累计量、单次增量和上下文估计必须按原生语义区分。同一响应的多条内容块或进度记录按稳定身份合并，累计字段取已观测最大值；不同请求或本地记录不能仅因 token 数值相同而合并。缺少上游请求 ID 时明确标注本地身份及跨文件重放的限制。

时间保留来源语义：Codex token_count 为原生事件记录时间；Claude 为 assistant 日志行时间；Kimi 为 usage.record.time；Antigravity 为 chat_start_metadata.created_at。不能统一宣称它们都是请求开始、完成、结算或重置时间。用于周期边界分配时须显式处理这种差异，跨边界且证据不足的记录保留不确定性。

### 确认纯订阅容量的扣费筛选

原始 token 统计、额度窗口观察、纯订阅容量拟合分别成立。容量拟合必须使用与同一额度降幅对应的完整请求集合：不能删掉 Credits / paid-extra / unknown 的 token 后，继续用剩余 token 对应整段额度降幅。

当前原生证据只足以将部分请求归为 inferred:subscription、inferred:paid_extra、confirmed:credits_involved 或 unknown。未耗尽的额度状态不是逐请求扣费凭证，正数 consumed_credits 只能证明涉及 Credits、不能证明整条请求完全由 Credits 支付；不得据此拆分 token。只有归因为 confirmed:subscription 且 ordinary_capacity_eligible=true 的内部已核验合同才可通过纯订阅筛选，其他类别全部阻断所在周期的纯订阅容量拟合。

筛选采用与 token 合计相同的时间、模型范围及排除模型；周期起点包含、最终额度观察包含。保留每类完整请求的次数与各 token 字段，不把分组数量当作实际扣款分摊。含任一未通过请求或来源读取失败时，整个周期退出普通订阅拟合，保留普通/缓存/输出/推理/总量原始合计和额度观察；没有可确认周期表示证据不足，不表示容量为零。

### 历史周额度与 Credits 的证据及推定估计

Codex 原生 session 的 token_count.rate_limits 可留存当时的周额度百分比、计划终点和 credits.balance；这些留存字段及其原生观察时间是历史读数的直接证据。离线索引只是可追溯的缓存，不能以索引写入时间替换原生时间。官方当前 usage 查询反映当前状态；官方 thread_usage/query_v2 对可用 session 可返回累计 balance_usage_credits 及周额度用量，但 available、partial、unavailable 分开保存，空值和不可用不当作零。session 累计值不能反推出每次请求的扣款时刻，也不能直接相加父子 session。

历史重建联合核对“同一主周额度池下降→首次观察为零→之后 Credits 余额下降”，并核对期间的自然重置、刷新卡及可信第三方统一重置报告。余额下降是账号观察区间内的变化，不能直接归到同一条 token 请求；结算延迟、充值、回升及新旧状态交错保留为限制。赠送金额减当前余额不直接认定为历史消耗；有回升的全历史序列不能整体二分搜索。旧日志存在不等于记录连续，也不能笼统断言历史额度全部丢失；分别报告实际保留、冲突及未覆盖的区间。

确认纯订阅拟合沿用上一节。观察性估计改用 inferred_observed_positive_weekly_descent_not_debit_receipts：在同一主周池中，以真实起点与终点读数的差值作为消耗百分点，只配对 (起点观察时间, 终点观察时间] 内的原生 token。不假设周起点一定为 100%，不要求必须耗尽或发生重置才使用已观察下降。达到首次零读数后停止该段，其后的 Credits 阶段不计；unknown/inferred 不升级为 confirmed:subscription。

下降段在冲突、超过 8 小时的观察间隔及超过 2 点的额度回升处断开，回升两侧的可靠下降分别保留。至多 2 点反向波动沿用显式噪声假设。每段至少真实下降 30 点，使用第一次最低值作为终点；用真实差值不需要凭公告推造满额起点。自然重置、用卡和第三方报告仍作为变化原因的证据单独核对，原因未知不抹除两侧实测差值，也不能升级为确定重置。

推定重建对失败来源定位时间范围；只有能枚举全部失败文件、解析时间戳并确认读取期间文件稳定时，才把影响局部化；无法界定时继续阻断。与失败时间交叠、重复请求时间范围跨段边界、已观察到周剩余为正而余额下降的区间交叠、未定价正数 token 均退出该段。模型组和账号身份歧义不靠放宽匹配容差解决；直接在原生曲线上建立段，不强行将旧报告终点对齐。余额观察缺失区间保留限制，不能以没有匹配余额下降来确认纯订阅。

周额度等价 API 数值以声明的冻结价表和模型/速度校正拟合，每个套餐、额度池及已知政策时期分别计算；未知套餐独立成组，原生 pro 标签也不证明 Pro 100 或 Pro 200。缓存输入从输入总量中拆分计价，推理量已包含在输出时不再相加。剔除离群周期后报告样本数量、部分周期数、样本内误差和未覆盖项；这类误差不代表置信区间或完整账号账单。估计只是 API 标价比较单位，不是 Credits 兑换率、实际扣款或可提取现金。

## 执行

每日入口 `scripts/provider_usage_daily.py` 于北京时间 09:00 触发。

每次模型执行都会消耗 token（模型处理文本时的计量单位）。Execution usage 负责把这些消耗可靠地记下来：执行工作进程（Worker）在执行中或完成时报告用量，Scheduler（持久调度器）去重后累加到按小时汇总的账本，AgentData（规范内容存储）保存每次执行最终报告的用量。Home 页的用量图表、运行环境指令 `GetUsage`（decision_4527448ad07f）和账号面板都从这里读取。

本文说明用量怎样规范化、怎样避免重复记账、按什么归到 Resident 和执行账号，以及查询接口返回什么。Home 页用量图表的统计口径见 [用量展示与归因](usage-attribution.md)，账号面板的数据来源见 [执行账号规范](../accounts/execution-accounts.md)。

### 先认识几个概念

- **五项用量字段**：`input_tokens`（送入模型的内容）、`cached_input_tokens`（其中命中 Provider 缓存的部分）、`output_tokens`（模型输出）、`reasoning_output_tokens`（输出中被 Provider 归为推理的部分）、`total_tokens`（Provider 报告的总数，或输入与输出之和）。缓存输入是输入的一部分，推理输出是输出的一部分，所以五项直接相加会重复计算。
- **增量（delta）**：执行尚未结束时上报的一段新增用量，带一个稳定的事件 ID。
- **最终用量（final usage）**：执行结束时报告的累计用量。
- **小时桶**：按 UTC 整点汇总的一小时。
- **Resident 归因**：按执行请求 `metadata.resident_id` 把用量归到具体 Resident。
- **账号归因**：按执行实际走的路由把用量归到执行账号（[ExecutionService 执行账号：目录、额度观察、接单阈值与调度设置](../accounts/execution-accounts.md)）。

### 一次用量怎样流动

```text
Provider 返回原生用量
          │
          ▼
Worker / Runtime 规范化为五项字段
          │
     ┌────┴─────────────────────┐
     ▼                          ▼
运行中的增量                  执行结束
     │ 按事件 ID 去重            │ 最终用量 − 已记部分
     └──────────────┬────────────┘
                    ▼
     Scheduler 小时账本（Provider、账号、Resident）
                    │
                    ▼
     SocietyService 按用户可见的 Resident 整理
                    │
                    ▼
     Portal Web 合并账号原生用量 → Home 图表与明细

执行结束 ──> AgentData 保存这次执行的最终用量
```

Scheduler 的小时账本适合按时间、Provider、账号和 Resident 做运营查询；AgentData 的执行记录回答“某一次执行最终用了多少”。两者用 `execution_id` 对齐，但小时账本本身不保存执行 ID 或会话。

### 设计点

- **用量先规范化成五项字段再记账。** 所有值转为非负整数，值为零的字段在结果中省略；Provider 原生的用量结构不保存，查询协议不绑定某个 Provider 的格式。
- **同一个增量事件只记一次。** 事件以“执行 ID + 事件 ID”去重；同一事件再次到达时返回重复，不再累加，即使第二次内容不同也按第一次处理。
- **执行结束时只补记还没记过的差额。** 最终用量减去已经通过增量记下的部分，逐项取不小于零的差，加到当前小时。
- **三种终态都记用量。** 完成、失败、取消都可以带上实际已消耗的用量；终态名称不改变已经发生的成本。
- **Resident 归因只认请求中的确切字段。** 只有 `metadata.resident_id` 完全符合 `resident_` 加 12 位小写十六进制时才归到这个 Resident，读取时先去空白并转小写；其他情况记为字面值 `others`。不从提交者、会话地址、目录、标题或会话反推 Resident。
- **账号归因使用执行实际走的路由。** 持续会话按请求的 Provider 与路由解析执行账号；Chat Completion 按请求的接口 ID 解析登记的 API 账号。不使用 Resident 当前绑定的账号推断历史。
- **Provider 记为执行它的 Provider 名称。** 例如 Claude Code 的执行记为 `claude`，Kimi Code 记为 `kimi`；独立 API 账号保持各自的身份。解析不到账号时 `account_id` 为空，表示“未记录账号”。

### 规范化规则

规范化器接受几种常见命名：snake_case（`input_tokens`）、camelCase（`inputTokens`）、OpenAI 兼容的 `prompt_tokens` / `completion_tokens` 和 `prompt_cache_hit_tokens`、输入与输出明细中的 `cached_tokens` 和 `reasoning_tokens`，以及外层的 `last` 对象（Provider 报告用量的位置：增量里是一次模型请求，轮次结果里是这个 Provider 轮次的合计）。

Anthropic 原生的 `input_tokens` 不包含另外报告的 `cache_creation_input_tokens`（写入缓存）和 `cache_read_input_tokens`（命中缓存）。规范化时三者相加得到统一的输入，命中缓存的部分写入 `cached_input_tokens`；输出明细中的 `thinking_tokens` 记为推理输出。结果只保留规范字段，所以再次规范化不会重复累加。`total_tokens` 缺失或为零时，用输入加输出补出。

记入账本的每一项都满足：输入包含命中缓存的部分，输出包含推理部分，总量等于输入加输出。

**一次执行可以包含多个 Codex 轮次。** Codex 每完成一次模型请求就发一次 `tokenUsage`：`last` 是这一次请求，`total` 是整个 thread 的累计。Worker 把每个 `last` 作为一条增量上报；Codex 客户端同时把同一 Provider 轮次内的请求相加，轮次结束时报告为 `last`，最后一次请求报告为 `context`。Resident 的一轮是一次执行，但执行中途送达的消息、中断后的续跑、Worker 交接和目标续跑都会在同一 thread 中开始新的 Provider 轮次，执行结果只带最后一个 Provider 轮次的合计。所以本轮用量以 Scheduler 的已记用量为准。Codex 子 agent 在自己的 thread 里发出请求，这些通知经 `subagent/event` 转给主轮次；Worker 同样把其中每个 `last` 作为增量上报，事件 ID 以子 thread ID 为前缀，计入本轮用量但不作为上下文大小。

**Codex 的 rollout 补齐 Worker 没收到的请求。** 实时通知只送给当前连着 thread 的 Worker。发布或重启时 Worker 交接的几秒内结束的请求，以及 Portal 加入子 agent thread 之前的请求，没有任何 Worker 收到。Codex 把每条 `tokenUsage` 通知同时写入 thread 的 rollout，记为 `token_count` 事件。所以 Worker 在每次执行尝试结束时（完成、失败、取消和交接都一样）读取主 thread 的 rollout，以及本执行期间工作过的子 agent rollout（按头部的 `parent_thread_id` 逐层找到），取执行开始以后开始的 Codex 轮次中的全部请求。它用与实时通知相同的方式算出事件 ID（子 agent 同样加子 thread ID 前缀），并带上写入时间作为 `occurred_at` 上报；实时已报的请求按事件 ID 去重。执行开始以前就开始的轮次属于更早的执行，不在此补记。rollout 从末尾往前读，遇到执行开始以前写入的请求或轮次开始就停止；持续几小时的执行会写下几百 MB 的 rollout，所以这次读取不受其他读取者 128 MB 的扫描上限约束。

**Claude Code 自己开始的轮次记入 Resident 的账本，不算进任何一轮。** 例外是本轮启动的后台子 agent：它还在运行时 Portal 轮次保持打开，CLI 为取它的 `<task-notification>` 自己开始的那一轮属于这次执行，由 Worker 上报、计入本轮用量（decision_b1ab45c4b3ec 的“子 agent 卡片”）。Portal 的一轮结束后，Claude Code 可能自己再开始一轮：它启动的后台任务完成了（`<task-notification>`）、另一个 Claude 会话发来消息、或者它关注的会话变为空闲。这一轮不属于任何执行，没有 Worker 上报它的请求。ExecutionService 每分钟读一次近期有执行的 Claude 会话记录，把不在该会话任何执行时间段内、也没有被任何执行上报过的请求，按请求发生的小时记入这个 Resident 和账号的账本。这些请求不进入任何执行的已记用量，所以 Chat 中每一轮的统计不变。每个会话已计到的时间点保存在对应的 Provider 会话记录中。Provider、账号路由和原生会话 ID 共同确定这条记录，同一请求只记一次；最近两分钟内的请求等它写完再记；某个 Resident 还有未结束的执行时，只计到这个执行被接受之前；超过 20 小时的请求不再补记，因为执行的去重记录在执行结束 24 小时后删除。派生出的 Claude 会话的记录开头是来源会话条目的副本，时间仍是原来的时间，这些请求已在来源会话中计过；所以每个会话只计 Portal 登记它（第一次执行开始后几秒内）以后的请求。

**Portal 没有发起的其他用量不计入。** 有人在 Codex 客户端里直接接着 Resident 的 thread 工作，这些请求不属于任何执行，不进入账本，也不进入任何一轮的用量。

**Codex 的上下文估计不是用量。** Codex 压缩上下文后，会发出一条只有 `totalTokens`、输入和输出都为零的 `last`，它是压缩后历史的估计大小，Codex 自己的累计总量并不增加。这条更新只作为当前上下文的大小，不记账，也不计入本轮用量。

**原生 Provider 的用量从它们自己的会话文件读取。** Claude Code、Kimi Code 和 DSH 报告的结果只覆盖最后一次查询，输入也不含缓存；Worker 重启后恢复的轮次会重新提问，较早的查询就丢了。因此适配器在每轮结束时（完成、失败和取消都一样）读取 Provider 的会话文件——Claude Code 的会话记录、Kimi Code 的 agent wire、DSH 的会话日志——取执行开始以来的每一次模型请求，按上面的规则换算，再以“Provider 前缀 + 请求标识”为事件 ID 逐条作为增量上报；恢复后的重报按事件 ID 去重。本轮用量是这些请求之和，最后一次请求作为当前上下文的大小。子 agent 的请求同样计入本轮用量，但不作为上下文大小：Claude Code 读取会话目录 `subagents/` 下本轮写过的记录，Kimi Code 读取同一 session 中各子 agent 自己的 wire。读不到会话文件时，退回到 Provider 报告的结果。

### 运行中的增量记账

Worker 通过 `scheduler.event` 发送类型为 `token_usage_delta` 的事件，`details` 中带非空的 `event_id`（最长 256 字符）和用量。调用要求 Worker 仍是这次执行的当前持有者，执行仍处于领取或运行中；过期的 Worker 或已经结束的执行不能追加。

有效增量在同一个 Scheduler 事务中完成三件事：写入去重表 `execution_token_usage_events`（主键为执行 ID 与事件 ID，执行记录删除时一并删除），累加到小时账本，并加入这次执行的“已记用量”。

增量默认使用 Scheduler 收到它的时间换算小时桶。增量带有 `occurred_at` 时使用这个时间：原生 Provider 的请求在轮次结束后才从会话文件读出，带上请求实际发生的时间，长轮次的用量因此分布在它真正发生的各个小时，而不是都落在结束的那个小时。执行记录的更新时间仍取 Scheduler 收到增量的时间。

### 执行结束时补差

Worker 提交终态时带上最终用量。Scheduler 逐项计算“最终用量 − 已记用量”，只把大于零的差额加到当前小时，并把这次执行标为已完成记账。于是：

1. 没有任何增量的执行，在结束时记下完整的最终用量；
2. 已经记过部分增量的执行，只补记剩余部分；
3. 重复提交终态或恢复重放不会再次记账；
4. Provider 报告的最终用量小于已记增量时，不写负数，也不回扣历史小时。

补差之后，Scheduler 把这次执行的全部已记用量写入结果的 `accounted_usage`。它是本次执行所有模型请求（跨 Provider 轮次、Worker 交接和恢复）之和，就是本轮用量。Scheduler 代为结束的执行（Worker 已不在时的取消、租约过期后的失败）同样带上它。

**Chat 的本轮 token 统计取已记用量。** 消息本身不保存用量，Chat 读取消息时按消息记录的执行 ID 从 AgentData 执行记录取用量。ExecutionService 在执行结束后把 `accounted_usage` 写入这条执行记录用量中的 `accounted`；Worker 写入的 Provider 报告保持原样，重放终态时只与 Provider 报告比较。统计显示在结束本轮的消息上，并优先取 `accounted`：正常完成的轮次是最终回复，停止或失败的轮次是记录了本轮执行 ID 的停止或失败通知；Harness 输入即使属于同一次执行也不显示。Resident 记录的 `last_turn_usage` 和 `/status` 取结果中的 `accounted_usage`，停止和失败的轮次也一样；结果中没有它时才退回 Provider 报告的本轮用量。上下文大小仍取 Provider 报告的 `context`，没有 `context` 时取 `last`。

终态写入、补差和已记账标记在同一个事务中完成。带用量的终态提交后，ExecutionService 发布 `portal.projection.changed.token-usage.snapshot` 通知，提示 Home 刷新。

### 小时账本

Scheduler 用一张小时表 `execution_account_usage_hourly(bucket_hour, provider, account_id, resident_id, 五项用量, updated_at)`，键为“小时 + Provider + 账号 + Resident”。所有用量都写入这张表。

数据库结构版本 15 留下的旧账本 `execution_token_usage_hourly` 没有账号维度；10-07 它的 11745 行按“小时 + Provider + Resident”并入这张表，账号为空（“未记录账号”），合并前后各组合计一致，旧表随后删除（执行库结构版本 18）。这些行的 Provider 字段如果恰好是某个登记 API 账号的 ID，读取时还原为这个账号，并归到它所属的 Backend；其余不推测账号。小时数据保留 400 天，Scheduler 初始化时删除更早的数据；去重表随执行记录一起清理；AgentData 中单次执行的用量按 AgentData 自己的规则保留。

### 查询接口

ExecutionService 的 `execution.token_usage` RPC 读取小时账本，当前 schema 是 `tfi.execution-token-usage`。

| 参数 | 规则 |
| --- | --- |
| `provider` | 必填，最长 120 字符，转小写后按标准身份解析；`*` 表示全部 Provider。也可以传一个登记 API 账号的 ID，这时只返回这个账号的用量。 |
| `start_hour`、`end_hour` | 取整到 UTC 整点，按左闭右开 `[start, end)` 查询；必须递增，跨度不超过 62 天。 |
| `include_accounts` | 可选，为真时按账号分行，每行增加 `account_id`；省略时同一 Provider 与 Resident 的各账号合并为一行。 |

返回 `schema`、实际使用的 `provider`、`start_hour`、`end_hour`、`rows` 和 `updated_at`（返回行中最大的更新时间，没有行时为空字符串）。`rows` 按小时和 Resident 排序，每行包含 `bucket_hour`、`resident_id`、只保留正值的 `usage`；查询全部 Provider 时每行还有 `provider`，按账号分行时还有 `account_id`。

这个 RPC 不接收 `actor`：它运行在可信的 ExecutionService socket 内，用户能看到什么由调用它的 Portal 服务决定。没有 `actor` 参数不代表普通用户可以查询全部账本。

### Home 用量的数据来源

Home 页的用量由两级整理得到。

**SocietyService 按用户可见的 Resident 整理。** 它以当前用户的身份，从 ResourceService 取得这个用户能看到的 Resident 及其 Lineage，然后查询全部 Provider、按账号分行的账本。查询范围从“今年 1 月 1 日”和“29 天前”两者中更早的那天开始，到本地下一个整点结束，按 62 天一段分批读取，再把 UTC 小时换算到 Portal 本地时区；Today、Week、Month、Year 四个页签和滚动 30 天序列都从这批数据得出。

- 可见的 Resident 得到名称、所属 Lineage 和独立的时间序列。Fork 出的 Resident 不折叠到来源 Resident 上。
- 合法但当前用户看不到的 Resident，只计入总量，不显示名称和明细。
- 记为 `others` 或不合法的 Resident ID 进入 `Others`。
- 同时生成计入缓存和不计入缓存两套结果：不计入缓存时，从总量中减去缓存输入，结果不小于零；缓存输入仍作为明细字段保留。
- 另外按“Provider”和“Provider + 账号”各生成一组 `scopes`，每组结构与总览相同，供页面按 Backend 和账号筛选；`account_id` 为空表示未记录账号。
- 查询失败时返回 `status=error`、最长 1000 字符的错误说明和空结果，`updated_at` 为空；页面据此显示失败，不会把“取数失败”当作零消耗。

**Portal Web 合并执行账号的原生用量。** 声明了原生历史用量能力的执行账号（目前是 Codex）会报告每日总用量，采集规则见 [执行账号规范](../accounts/execution-accounts.md)。Portal Web 只对已经结算的日期（昨天之前），按 Provider 用账号原生日用量减去账本中同一天同一 Provider 的已记用量，差额计入“未登记”部分。账号原生日用量包含缓存且无法拆分，所以差额只计入“计入缓存”的结果，“不计入缓存”的结果只使用账本并标明差额未计入，展示口径见 [用量展示与归因](usage-attribution.md)。它不跨 Provider 抵扣，不推测近期用量，也不把账号总量分配给某个 Resident。

Scheduler 负责时间汇总，AgentData 负责单次执行记录，执行账号的原生接口负责 Provider 侧的总量，ResourceService 负责当前用户能看到哪些 Resident。四个边界分开，才能同时解释成本、执行内容、归因和权限。

### 一致性边界

增量去重、小时累加和已记用量更新在同一个 Scheduler 事务中完成；结束补差、终态写入和已记账标记也在同一个事务中完成。这样 Portal 的重试不会让账本重复计数，但无法纠正 Provider 自己报告错误的数字，也不会让五项细分变成可以相加的总量。

Claude Code 的原生订阅用量从会话记录中的每次请求进入账本，按请求的 Provider 和确切 Resident 归因。订阅本身的剩余额度由执行账号观察负责；订阅不提供额度接口时，页面显示额度不可用，不会把已消耗的 token 换算成剩余百分比。

格式名与版本须精确匹配当前规范值，校验规则见 decision_86aed2f0e8c7；本篇同时校验各字段和结构版本，不接受历史前缀或其他版本。

### 离线周额度审计缓存

离线统计缓存用于审计账号的周额度窗口，与 Scheduler 的实时增量账本分开。缓存层统一拥有来源扫描检查点和事件的段式存储，串行与并行解析使用同一个存取契约。缓存压缩不查询 Provider，不修改原生会话文件，也不补写实时账本。

同一来源、原生会话、执行会话、模型、速度档和身份阶段内，只有带同期原生周额度读数的连续记录才可形成下降段。段内各周窗口的身份、模型范围和重置终点保持一致，剩余百分比不回升，且至少出现一次实际下降。时间倒退或相等、重置终点改变、额度回升、身份或档位变化、付费额外用量状态变化、陈旧或冲突读数、缺失证据都会断段；只有平值的记录不被标成下降段。这里的可信指观测连续性，不是逐请求扣款证明。

下降段保存起止时间、额度端点、请求记录数和各 token 字段合计；段内成员以无损压缩保存原始规范化事件。段合计是成员之和，尚未替代报告按请求身份去重后的合计；重复响应、任意时间切片、重置边界分析和执行归因仍通过还原成员执行，不能把整段用量全部归到段首或段尾。每块至多包含 256 条记录，追加只重组最后一个块，来源重写则原子替换对应缓存和扫描检查点。

既有缓存整理在写事务内完成，并逐来源验证整理前后还原事件数量及规范化摘要一致；失败回滚。释放已腾出的 SQLite 空间需显式整理数据库。缓存格式与解析器指纹分开：存储规则变化不要求重读原生历史；已经存在的解析器不匹配不会因整理缓存被认可或清除，仍需显式重建。

### 订阅账号的每日机械审计

每日审计只有一个时间事件和一个 RunScript 入口，按原生 tier 收集、离线 usage 增量统计、reset 卡到期提醒的顺序执行。账号监控器继续独立负责既定的 usage 主动查询准入，但不再承担 tier 的定时查询；Home 从持久观察库批量读取订阅资料，避免进程内旧快照遮住每日更新。

tier 使用原生账号信息，每个账号成功收集后保存观察时间和来源，同一北京时间自然日内复用；跨日准入不受前一天执行秒级延迟影响；失败保留旧值并标陈旧。Antigravity 每日直接调用原生 ACP authenticate 获取 tier，不创建模型会话或调用 /usage；页面缓存仍保留实际观察时间。所有 Provider 返回旧日档位时采集失败，不把读取旧缓存算作当日完成。

usage 阶段只读原生历史、已有额度观察和增量检查点，不主动获取 usage、不开始模型对话。正常每日入口不隐式重建；解析器不匹配或基线未初始化时明确失败，由维护操作显式初始化。历史解析的存储压缩规则见上节。

reset 提醒复用同一次账号快照，列出未来 7 天内到期且可用的卡，逐行通知所有活跃 portal_admin；没有符合条件的卡则不发送。每日同一批到期卡对同一收件人的通知 ID 稳定，重复运行不重复投递。某一阶段失败仍执行后续阶段，整次结果保留失败状态；互斥键阻止定时与手动入口重叠执行。该工作流由当前 Resident 的权限执行，不借用收件人或 Lineage Leader 身份。

### Codex / Claude 重置日志分类的执行

`scripts/provider_usage_resets.py` 提供分类器，`provider_weekly_usage.report_account` 自动调用并写入 JSON 的 `reset_classifications` 和 Markdown 的 Reset observations 表。沿用每日统一 usage 触发，不增加原生查询、刷新卡兑换或模型调用。

`RefreshJournal` 在现有 refresh.sqlite 中新增 reset_snapshots 和 reset_home 游标表。首次升级补读现有 Home 观察记录，不重扫 token 文件；之后复用递增 ID 和最近 24 小时迟到提交重放。原生额度时间、刷新卡时间分别核对，不能用页面刷新时刻替代。历史日志缺卡片或缺观察区间时保持证据缺口。

公告由现有 --provider-events 显式导入，不自动把第三方汇总视为官方来源。全局重置事件接受 official_verified=true 与核验后的 official_url，或可信来源名单内的第三方记录（优先保留原文帖子／文章链接；没有官方公告时保留第三方来源 URL、事件 ID 和存档内容摘要）；两者保留不同证据等级，可用 account_ids、window_ids、quota_groups 限定范围；completedAt 仅用于和日志变化区间比对，不作为精确重置时刻。该标记记录人工核验结论，域名校验不代替对公告正文及适用范围的核验。

### 公告自动发现与四类账号的接入状态

每日统一入口在 usage 统计前运行 `scripts/provider_usage_announcements.py`，按可信名单中启用的来源分别获取候选：Divin 覆盖 Codex/Claude，AGY Resets 覆盖 Antigravity；各来源在同一北京时间自然日独立复用缓存。Divin 候选存入 `features:provider_usage/announcements/candidates.json`，AGY 候选存入同目录的 `agy_resets-candidates.json`，分别保留抓取时间及内容摘要；将已核验事件及符合推定准入的已完成全局重置事件写入 latest.json 并传入 --provider-events。带有效 HTTPS 原文帖子／文章链接的事件使用链接级证据；名单内允许报告无公告重置的来源，可凭明确报告、事件 ID 和内容摘要进入报告级推定候选。非法链接不作为原文证据；卡片发放、政策变化及未完成事件不通过这一路自动准入。网络或解析失败时保留原抓取时间和旧数据，报告 partial/failed，不伪装为当天取得新数据。

第三方载荷自称 official_verified 不产生信任。reviewed.json 中的核验记录须匹配事件 ID 和 evidence_digest，并附允许的官方 URL；上游内容改变使旧核验失效。X 员工或机构账号的帖子可作为带链接的第三方公告佐证，使用 third_party_with_original_links 等级，保持 official_verified=false；存在原文链接不表示已经读取或独立核验原帖。报表的 announcement_evidence 保留发现状态、各来源独立的状态与抓取时间、可用推定候选数及待核验事件 ID；每次重置另存所匹配公告的等级、原文链接、原始 scope 文字和限制。没有匹配的公告、账号额度回升或卡片不变证据时，统一重置原因仍保持未知。

Kimi、Antigravity 已接入同一 Home 日志重置分类器，分别保留账号、额度池和窗口身份。周期长度取实际原生字段；缺失时只依据明确的 limit5h/limit7d、seven_day 和原生 Five Hour/Weekly Limit Remaining 标识识别，不从距离终点的时间猜周期。Kimi 新旧套餐可返回不同窗口，不凭套餐名称创造缺失周窗口。两家现有日志没有刷新卡观察，卡数未知；不能据此确认主动用卡或“卡数不变”。Antigravity 已接入 AGY Resets 推定报告；Kimi 尚无启用的可信统一重置报告源。两家卡片观察仍缺失，非计划回升保持 unknown，不能仅凭新接入报告改变原因。

### 可信第三方来源名单与无公告重置

来源名单由 `scripts/provider_usage_announcement_sources.json` 统一维护，代码通过同名 Python owner 读取；证据准入不再分散维护多个第三方白名单。每项记录采集地址、覆盖 Provider、可信／候选状态、采集开关、是否接收无官方公告的重置报告、复核日期、持续更新依据、浏览量事实及限制。

优先考虑长期持续更新、浏览量或社区使用有公开依据、记录有时间和范围、提供纠错或撤回机制的来源。未知浏览量记为 unknown，不将事件归档跨度当作站点运营年限，也不将转载同一帖子视为多个独立证据。当前 Divin、AGY Resets 为已启用推定来源；Claude Resets、Reset Radar、ResetBell Kimi、WhenReset Kimi 为候选，尚未启用采集或证据准入。前两项直连或语义映射有缺口；ResetBell Kimi 混有优惠/政策内容且无已审查的已执行重置导出，WhenReset Kimi 历史稀少、精确发生时间及机器接口未验证。所有来源的浏览量均无已核实数据。

官方刷新不要求每次都有官方公告。可信名单内的明确第三方报告可与本账号非计划额度回升、卡片数量及集合不变共同支持 provider_global 推定。报告级证据保留 source_id、source_record_id、evidence_digest、report_url 和范围文字，标为 trusted_third_party_report，不升级为 official_verified。没有第三方报告或卡片数据未知时仍不能仅凭额度回升确认统一重置。

### Antigravity 公告的适用范围

每日采集器直接读取 https://www.agyresets.com/api/v1/resets?limit=100 的结构化历史，与 Divin 分源缓存、分源报告失败；一源失败仍保留其他源的新记录，失败源旧抓取时间不推进。发现分页未取完时拒绝替换缓存并报告失败，避免把截断归档当成完整结果。

AGY 的 announced_at 标为 announcement_time，仅用于区间相关，不能作为实际到账时间。只接收 plans 明确为 all 且无 limit_change 的 weekly/unspecified 记录；rate_limit 类型的具体窗口不明、套餐范围不明、纯扩容及模型范围不能映射的记录暂不准入。gemini 只映射 Gemini Models；argon 不猜测映射到 Claude/GPT；models 明确为 all 才包含两个已知原生组。weekly 类型还限定原生 Weekly Limit Remaining 窗口。导入、分类及报表保留这些范围、原文链接和时间限制。

### Claude 原生刷新权益的执行

Claude 从  /api/oauth/usage?cedar_ember=1&skip_spend=1，成功空白为 0，非空 grants 汇总有效的 resets_left；starts_at/ends_at、权益 id 和剩余次数写入 Home 账号事实及脱敏查询日志。只对既有原生 CLI 观察的新版本读取一次，无新增会话、兑换或另一层 10 分钟判断；登录和 token 刷新仍由 CLI 管理。失败保留旧值，取消查询回收本次 HTTP 观察，不影响模型会话。

同一 grant 可含多次刷新机会：日志保存 remaining_count，重置分类器核对各 grant 的次数合计与账号可用次数；仅一个有效期内权益减一且非自然周期回升时支持用卡推定。卡片集合相同但次数重分配不当作“不变”；次数下降无法排除到期时保持未知。七日到期提醒沿用现有每日入口。

刷新权益观察器由 Execution 进程内的稳定 owner 持有，按登记账号目录隔离；账号目录投影重建不重置观察版本和结果，避免被动轮询重复 GET。

### 各 Provider 的刷新卡证据

Kimi 的原生用量接口没有刷新卡字段时，次数保持未知。加油包按额外付费用量处理。

Antigravity 的原生 ACP /usage 成功完成并解析出额度窗口、没有刷新卡字段时，记录 refresh_cards.status=observed、available_count=0、cards=[]、basis=native_field_absent_as_zero，沿用该次原生观察时间。该 basis 明确零来自接口缺项规则，并非厂商返回了数值零。失败或不支持 /usage 不产生零卡观察；保留此前事实并标陈旧。历史缺失卡片记录不回填零；新记录供后续重置原因推定，不能追认过去日志。Home 详情显示 Antigravity 的零次数，整框悬浮；没有新增原生查询或模型会话。

### 公告时间与原生重置时间

公告发帖时间、原生计划重置终点、账号实际变化区间是三类事实。AGY Resets 的 announced_at 和来源 posted_at 均不能替代账号实际刷新时刻。账号只保存两次有效观察之间的 observed_change_between，actual_reset_at 未获直接证据时保持未知。

### Antigravity 与 Kimi 每日官方重置消息核查

`scripts/provider_usage_official_news.py` 与档位采集、用量统计共用每日触发入口。

官方来源由统一来源名单 check_daily 项登记：Antigravity 官方更新日志 https://antigravity.google/docs/changelog 、Kimi 官方公告栏 https://www.kimi.com/en/help/kimi-blackboard 、Kimi 官方额度更新规则 https://www.kimi.com/en/help/membership/membership-update-rules 。Antigravity 团队原帖的 AGY 汇总继续每日采集，保留其第三方等级。核查覆盖所列来源，不声称全网或所有社交账号都已查遍。

每个来源每日成功获取一次可读正文，保存正文、内容摘要、真实检查时间、重置相关上下文和来源 URL；忽略脚本/样式内容，空白或不可读页面为失败。首次记录 baseline_recorded，此后内容相同为 no_change，变化为 changed_review_needed；常规周期说明也可能匹配关键词，不能据此认定新增统一重置。原文变化不直接更改账号额度、不生成实际重置秒点；没有变更只表示所列页面未变，不能推导当天绝无官方刷新。

失败保留上次成功检查时间，结果标 failed/partial，不冒充当日无新消息；不阻塞其他来源及后续每日阶段，整次每日结果保留失败。快照和最新结果位于 features:provider_usage/official-reset-news/。

### 原生用量字段与解析规则

| Provider | 数量的直接来源与字段语义 | 来源可证明什么 | 解析规则 |
| --- | --- | --- | --- |
| Codex | 官方客户端 rollout 的 token_count.info；last_token_usage 是单次更新，total_token_usage 是累计状态，同一累计状态可再次发出。 | 客户端保存的原生用量及额度观察；累计状态重复不代表新请求。仅 total 的上下文估计不作为新增消耗。 | 沿用共享 codex_token_usage_delta 与累计指纹；缓存输入、推理为子集。fork 导入现按父会话中已有的原生 turn ID 排除；不再使用 1 秒阈值。父日志或轮次证据缺失明确报告缺口。 |
| Claude | 官方 CLI assistant.message.usage；普通输入不含 cache_creation_input_tokens 与 cache_read_input_tokens，统一输入须三者相加。 | 已保留响应报告的 token；同一 message.id 的内容块属于同一个响应。 | 按响应身份逐字段最大值合并；输入不漏缓存、不再把缓存加到总量第二次。该规则与官方缓存字段说明一致。历史导入或缺失仍不能算完整账单。 |
| Kimi | @moonshot-ai/kimi-code 2.4.1 安装包 agent-core-v2 的 usageOps.ts 定义 durable UsageRecord，usageAgentModel.ts 逐事件 addUsage；llm/usage.ts 的 inputTotal 为 inputOther + inputCacheRead + inputCacheCreation。 | 这是客户端持久保存的增量事件，不是对文本重新分词的估算；当前 schema 没有厂商请求 ID。 | 原在线整行哈希会让相同的两条增量共用账本 ID；离线缺少 agent 过滤。已改为共用身份/归属规则，保留相同记录的各次出现，并保留已有账本首条 ID。恢复重读不生成新的首条 ID；有显式请求 ID 时按同一请求合并。 |
| Antigravity | 安装的原生客户端 conversations SQLite.gen_metadata 中 ChatModelMetadata.usage；本机解析依照已核对的 1.4.5 protobuf 描述符。 | 原生客户端保存的响应元数据；其字段映射依据本机程序格式，权威范围弱于公开、稳定的厂商导出契约。 | 输入、缓存及推理按现有描述符映射；created_at 是请求开始元数据。不能把客户端逆向格式等同于厂商账单、承诺跨版本兼容，缺失记录也不能补零。 |

官方核对入口：Codex 源码 https://github.com/openai/codex/blob/main/codex-rs/core/src/session/mod.rs 与原生恢复测试 https://github.com/openai/codex/blob/main/codex-rs/app-server/tests/common/rollout.rs ；Claude 输入字段说明 https://platform.claude.com/docs/en/build-with-claude/prompt-caching 。Kimi 以实例真正运行的安装包代码为依据，不能用另一款同名 CLI 的文档代替；Antigravity 以已安装描述符为格式依据，不冒充公开服务端审计接口。

脚本正确性与来源权威性独立验收。正常数据格式的解析正确，也不能使不完整历史或来源不明确的账号归属变为权威。历史来源默认仅能说明已保留部分；当前日志也必须以执行时实际路由、绑定和连续记录证明归属，不能用当前目录或当前登录反推过去。local_manifest 在唯一原生会话到执行路由映射存在时优先采用该映射，缺失时的账号目录只是发现来源的依据；其结果不能升级为逐请求扣款证明。容量拟合保留订阅 / Credits / 未知筛选边界。

### Codex fork 的原生轮次归属规则

fork 的新 thread ID 与来源 thread ID 分开保存。统计读取子 rollout 首条 session_meta 的 forked_from_id，定位同一账号 sessions / archived_sessions 中父日志，核对父 session_meta.id；显式导出可在来源中提供 fork_parent_path。子日志中的祖先 session_meta 不得覆盖子 thread 身份。根 sessionId 也不能代替独立 thread ID。

父日志原生 task_started / turn_context 的 turn_id 构成继承轮次集合，包含父日志已复制的更早祖先。子日志逐条维护当前 turn ID：存在于父轮次集合的 token_count 属于继承历史，排除重复记账；不在父集合的当前轮次属于子会话新活动，按原生累计指纹去重。没有秒级阈值，不依赖子日志重写时间；继承耗时超过 1 秒不会漏排除，子新轮次在创建后立即发生也不会误删。子会话再次把继承历史送给模型所产生的新请求，仍按新 turn 的实际 input/cache/output 正常计入。

缺少父日志、父身份不匹配、父用量无可识别 turn 时，整个来源报告 fork_parent_history_unavailable_or_invalid 并记录读取失败，不推定为零用量。子 token_count 缺少当前 turn 时排除并报告 fork_request_without_turn_identity_excluded，不能当作已完整统计。父日志移到归档后可重新定位；父文件读取期间改变则失败重试。父轮次索引按文件身份和修改签名做有界进程缓存，增量检查点保存当前 turn 与继承 ID 集合，避免追加时再次扫描历史；缺证来源未成功提交检查点，后续可重试。正常增量仍遵循原有文件变化与事务规则。

此规则修复统计归属，不改变实际 fork 的上下文选择。官方 lastTurnId 可指定继承截止轮次；实例已有父子关联已经足以在父日志完整时识别继承的 turn，统计无需凭猜测给现有 fork 请求添加截断参数。官方协议说明：https://developers.openai.com/codex/app-server/ 。

CodexSource 和串行、并行增量读取共用 `scripts/provider_usage_codex_fork.py` 的父日志解析规则。解析器指纹包含该模块。

Kimi 的解析契约对应 @moonshot-ai/kimi-code 2.4.1；Antigravity 的字段映射对应 1.4.5 protobuf 元数据。升级格式时复核字段映射。

### 计价与周期边界

未知档位周期保持独立 unknown 分组，不再并入同一时期最常见的已知套餐。已定价模型的 token 费用不能代表包含未定价模型的整个周期：存在正数未定价 token 时，该周期不参与拟合、不给出完整的等价额度，保留 fit_exclusion_reason=unpriced_model_tokens 和缺价诊断；全部周期均缺价时也保留排除原因。

周期从计划起点开始计入，最低额度观察时刻作为本段结束观察可包含同一时刻的请求；最低观察后的请求另计，查询终点、计划重置终点及下一周期起点均不串入上一周期。总 token 字段、缓存输入与推理子集仍分别保留，不能直接把五项字段相加。

### 周期扣费归因

scripts/provider_usage_funding_filter.py 负责将逐请求归因聚合为周期的 funding_filter，复用容量聚合器的模型范围、时间边界和前缀求和规则，不增加按周期重扫原生文件。report_account 将 Attributor 的输出实际接入筛选，quota_attribution.ordinary_capacity_filter_applied=true；weight_report 的 fit_basis 同时拒绝 ordinary_capacity_eligible=false，部分周期也不能绕过筛选。

缺证且原本观测耗尽的周期改为 funding_unverified，保留 observational_status 和 observational_tokens_at_100_percent_same_mix；对外纯订阅 tokens_at_100_percent_same_mix、weighted_capacity 为空，清除旧拟合标记，防止重放旧报告遗留估计值。再次应用筛选不丢失原始观察；有新证据重算时按原始观察恢复。只修改报告聚合，不修改 token 原生日志、账本或原生缓存。

JSON 保留每周期各证据类别的请求次数及 token 字段。Markdown 明确整周期筛选与“非零容量但证据不足”的区别；weekly_cycle_diagnostics 增加 funding_unverified_cycles 和 ordinary_subscription_funding_not_verified，不将确认容量周期为零解释为不存在周窗口。

### 历史档位与周窗口重建
历史档位以官方历史为主、原生 plan_type 为辅。每笔已付款交易从创建时刻提供一个自然月权益；同档支付重叠时合并延长，距推定月末不超过 24 小时的同档支付视为连续续费。月内更高档支付是立即升级边界，旧档在该时刻结束，新档重新计一个月；同档或更低档支付不能缩短旧权益。官方当前订阅的 `active_until` 用于校准最新周期终点；`active_start` 跨多个周期时优先匹配同档 paid，匹配不到才从终点倒推一个自然月。void 发票不参与填补。原生档位新增覆盖要求起止附近 5 分钟内均有一致样本；每段证据和月付假设单独保留，不冒充不存在的付款记录。
正确的重建应将账号/额度池身份、原生状态新鲜度、重置终点、额度回升、自然到期、官方/可信第三方适用事件、卡片实际使用和套餐生效变化共同纳入约束。官方重置和用卡证据参与决定边界，不能事后才用于贴标签。卡片发放不等于使用；公告时间不等于账号实际刷新时间；付款时间不等于档位生效时间。

自然到期、统一重置或用卡等额度刷新建立周期边界；套餐改变额度分母时另立计价统计区间，保留其与额度周期的关系，不一律称为重置。观察冲突或缺失则保留不确定区间，不用固定秒数容差、频数多数或公告时点强行选出唯一状态。
主周池先按周刷新终点的实质变化重建状态，再以额度回升、旧终点自然到期及已知事件确认边界。官方统一刷新或刷新卡使 `resets_at` 立即变为“刷新时刻 + 一周”；旧终点短暂回现按陈旧状态处理，浮动的“当前时刻 + 一周”满额终点不单独建窗。事件证据用于确认和解释边界，不用公告时点替代账号实际观察。
