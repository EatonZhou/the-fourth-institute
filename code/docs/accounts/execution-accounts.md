# ExecutionService 执行账号：目录、额度观察、接单阈值与调度设置

## 规范

本节统一规定所有订阅账号必须达到的要求，覆盖 Codex、Claude、Kimi、Antigravity。Provider 的接入方式、缓存能力和当前实现状态记录在“执行”部分；实现尚未满足要求时列为缺口，不降低本节要求。

### 档位获取

每个订阅账号每天（北京时间自然日）至少成功向原生权威来源获取一次最新 tier，保存账号、来源和实际上游观察时间。每天读取旧缓存、复制旧值或更新本地读取时间不算当天获取成功。当天已由正常业务或其他获准读取取得的权威档位，可作为当天证据；各账号、各 Provider 执行相同标准。失败保留旧值并标陈旧，记录原因并安排重试；当天未取得最新权威事实的账号必须明确标为未达标，不得把缓存读取成功记作完成。

档位编码与页面展示的参考月价分别保存。标准月价不能替代原生档位事实，也不能作为该账号实际付款金额。

执行账号在 Home 摘要中分别提供用量窗口和参考月价。两者只使用已有观察，不触发原生查询。展示结果不参与额度判定、接单、切换和计费。

Provider 在声明中绑定订阅展示策略。窗口策略根据已有读数和档位给出顺序、标签、分组和占位规则，指定采集失败且已有耗尽记录时是否保留其他陈旧读数。价格策略指定地区价目、缺省地区和档位字段的匹配顺序。策略还声明是否展示档位编号和刷新卡。未声明策略时按原生顺序显示读数，月价未知，隐藏刷新卡。公共投影统一处理数值有效性和价目有效期。

- `quota_windows` 按展示顺序给出窗口身份、标签键、可选分组标签键、是否适用、是否进入摘要、是否按周刷新、读数状态、剩余百分比、观察时间、重置时间和陈旧标记。百分比未知时为 null，零是有效读数。首页跳过不适用的窗口，适用但未知的窗口显示占位。摘要外的耗尽窗口仍提供提示，陌生窗口保留原标签或身份。原生 `rate_limits` 和调度阈值的判断保持独立。
- `monthly_estimate` 按档位和价目适用地区匹配。通用价目标为 global，分地区价目必须匹配已知地区。估算给出金额、币种、参考来源、依据版本、生效时间和可选失效时间，时间以 UTC 秒表示，生效时刻包含在有效期内，失效时刻不包含。版本时间表示 Portal 采用该版参考价的时间。缺价、地区不明且无通用价、未生效或已失效时状态为 unknown，金额与币种为空。详情保留套餐名并提示月价未知。页面重新渲染缓存时同样遵守失效时间。

### 额度获取

额度归属优先使用会话绑定与已存账号的精确路由，包括服务账号的有效空路线。需要显式选择账号的 Resident 在未配置时不归到默认账号。普通额度关闭仍随观察结果恢复，人工关闭和拒绝恢复独立处理。

参与自动查询的订阅账号至少每 8 小时成功获取一次最新原生额度。两次主动查询成功之间的间隔不得超过 8 小时；已知额度窗口更早重置时，应在重置后及时获取新窗口读数。后台应按账号的成功时间安排到期查询，不能依赖用户打开主页，也不能等超过 8 小时后再等下一个小时检查。查询失败不算完成；应记录缺口，在允许的查询时机重试，不把旧值或本地读取时间当成新成功。

同账号主动额度查询只有一个权威 10 分钟准入口，手动、自动和强制刷新均经过它。已发出上游请求或无法确认是否发出的失败保留间隔；确认没有向额度上游发出请求的本地失败不占间隔。对话顺带获得的额度和缓存读取不占主动查询间隔，也不改主动查询成功时间；它们可以更新展示与审计事实，但不替代上述主动查询周期。

后台轮询从已登记账号中排除停用账号和登录状态为 `login_expired` 的订阅账号。重新启用或重新登录后，下一轮依据最新状态安排观察。

Antigravity 在用户手动刷新或已记录的原生额度窗口到达重置时间时查询额度。多个已到期窗口由一次账号查询覆盖。查询失败后，已到期的重置点继续等待查询，按同一账号的 10 分钟准入间隔重试，直至成功观测更新重置时间。重启后按上次成功观测和持久化准入记录恢复待查重置点。缺少已知重置时间时等待手动刷新。优先复用已有进程和原生会话。每次主页刷新实际采用的账号内容均应追加到日志，保留来源、实际观察时间、缓存复用或失败状态。

### 完成判定

每日 tier、8 小时额度查询和每日离线 usage 统计是不同数据产品，分别记录完成证据与失败状态。单个账号未达标必须能够识别；整个任务正常退出、成功读取旧缓存或产出统计文件，都不能证明每个账号已取得最新权威档位或额度。

## 执行

每日统一入口先采集套餐档位，再统计用量并检查刷新卡。各 Provider 的原生档位来源如下。

- Codex tier：原生 app-server 的 account/read.planType。
- Claude tier：原生 auth status --json 的 planTier/subscriptionType。
- Kimi tier：账号原生服务 oauth/userinfo 的 userLevel/userLevelName。
- Antigravity tier：每日直接执行原生 ACP authenticate，提取其响应中的 tier；不创建或加载模型会话，不调用 /usage。

Resident 调用模型时，最终要落到某个模型服务供应方（Provider）的某个账号上，例如 Codex 的 `codex_alpha` 或 Claude Code 的某个订阅。这样的账号称为**执行账号**。ExecutionService（Portal 统一执行模型请求的后台服务，见 decision_25eb93d803a4）负责维护全部执行账号：列出有哪些账号，读取每个账号的剩余额度或余额，按账号限制同时运行的任务数和发送节奏，并向 Society 提供关联 Resident 的接单阈值及观测。

Home 页的账号面板、Resident 的会话设置、Scheduler（持久调度器，见 decision_8ac0b5a6c0e5）和 HATG ISA 的运行环境指令（decision_4527448ad07f）读取的都是这里的同一份账号数据。本文说明账号数据包含什么、额度样本怎样影响接单状态、调度设置怎样保存，以及对外接口。Codex 新会话怎样选择账号见 [Codex 账号路由](../routing/codex-account-routing.md)，页面用量口径见 [用量展示与归因](../usage/usage-attribution.md)。

### 先认识几个概念

- **执行账号**：一条可以承接模型调用的账号，由全局唯一的 `account_id` 标识。每个执行账号属于一个 Provider，并记录它对应的原生路由、容量键、额度策略和计费账号。
- **路由（route）**：Provider 自己识别账号的方式，例如 Codex 账号对应的 App Server socket，或 Claude 的 profile ID。路由记录在会话和请求的 `backend_route_id` 中。已经建立的模型会话固定属于它的路由；切换账号需要迁移会话，流程见 [会话切换](../routing/session-account-switch.md)。
- **容量键（capacity key）**：Scheduler 按它把会争用同一账号资源的执行归为一组，限制并发和发送间隔。容量键由账号适配器给出，例如 `codex:alpha`、`account:example_api`。公开的账号名改变时容量键保持不变，已保存的调度设置不会丢失。
- **账号适配器**：每个 Provider 一个的翻译层。它知道原生账号目录、别名、默认账号、模型目录和额度读取方式，把这些翻译成统一的执行账号。账号适配器之外的代码只使用 `account_id`，不根据 Provider 名称走不同的代码路径。
- **额度指标**：reserve 账号按订阅窗口的剩余百分比观察，有计费账号时可按余额观察；none 表示没有订阅窗口。
- **计费账号（`billing_account_id`）**：账号适配器声明的“这个执行账号从哪个 API 账户扣费”。多条执行路线可以共用同一个计费账号和同一份余额读数。
- **额度样本**：一次读取到的剩余额度或余额，带采样时间和有效期。
- **Close 阈值**：值为零时停用；支持的指标有完整有效样本且严格低于正阈值时，Society 可关闭关联 Resident 的接单。
- **binding 例外**：记录有权主体的放行或特定 Session 的 credits 授权，供接单观察者核验作用域。

Scheduler 从 Resident 的 `quota_reserve_override_json` 读取当前有效的限范围放行。建立或切换会话期间，`credits_preparation_policy` 将临时放行限定在获准的账号和具体执行上。Resident 提交策略变更后唤醒等待中的调度器。

### 当前登记的执行账号

账号来自 ExecutionService 的账号登记：PostgreSQL schema `execution_accounts` 的表 `registrations`，每行一个执行账号，记录 Provider、取得方式（订阅登录 `subscription_login`、引用模型 API 的 `api_profile`、Provider 已有服务身份 `service`）、路线、初始并发（省略时默认 10）和 Provider 专有配置；登记由 `RegisterProviderAccount` 等指令维护（[AI 执行账号登记与管理页：Provider、执行账号与模型 API](backend-registration.md)）。模型 API 是在 Portal 登记的可直接调用的 HTTP 模型接口，`api_profile` 账号用 `config.api_id` 引用它。各 Provider 的账号适配器把登记行翻译成执行账号，ExecutionService 启动时合并成一份目录。账号 ID 必须全局唯一，重复时服务拒绝启动。

| Provider | 账号 | 容量键 | 保护方式 |
| --- | --- | --- | --- |
| Codex | Provider 为 `codex` 的登记，例如 `codex_alpha`；去掉 `codex_` 前缀后的名称（如 `alpha`）是只在适配器内使用的别名 | `codex:<名称>` | 订阅登录按订阅窗口剩余百分比；`api_profile` 按所引用模型 API 的余额 |
| Claude Code | Provider 为 `claude` 的登记：原生订阅账号，以及引用模型 API 的账号（例如 Claude-on-DeepSeek 的 `example_api`） | `account:<账号 ID>` | 原生订阅按剩余百分比；`api_profile` 按余额 |
| Kimi Code | Provider 为 `kimi` 的登记：原生订阅、既有 Kimi Code 服务和引用模型 API 的账号 | `account:<账号 ID>` | 原生订阅从账号原生 OAuth 服务读取订阅额度窗口，按剩余百分比观测，不关联 API 余额；既有服务以站点配置 `deployment.kimi.provider_profile` 指定的模型 API 为计费账号（默认 `kimi_example`）；站点没有登记这个模型 API 时，`ListProviders` 不提供 Kimi 的 `service` 接入方式，已有 `service` 账号的“测试并完成”直接说明缺少共享服务并建议改用订阅登录或模型 API 账号，不提交注定失败的测试，`api_profile` 以所引用的模型 API 为计费账号 |
| DeepSeek Harness、OpenCode、Google Antigravity | 对应 Provider 的登记，每行一个账号 | `account:<账号 ID>` | 引用了模型 API 时按其余额；没有引用时无关联 API 余额 |
| 独立 API 账号 | Provider 为 `provider_api` 的登记，每个引用一个模型 API | `account:<账号 ID>` | 按余额 |

没有对应执行账号的请求（例如没有登记账号的 Chat Completion）使用共享容量键 `shared-ai`。会话释放请求使用 `session-control:<provider>`，不占模型执行容量。

### 设计点

#### 账号身份与调度设置

- **并发按账号计算。** 同一个账号上的原生 Agent 调用和 API 调用共同占用该账号的并发上限，不按 API 或 Provider 另分一份容量。DeepSeek API 与 Claude-on-DeepSeek 都使用 `example_api`，共用 `account:example_api` 的并发和派发间隔。

- **每个执行账号有一组独立的调度设置：最大并发、两次派发之间的随机间隔范围、Close 阈值和允许使用 credits。** 设置按容量键保存在 Scheduler 的 PostgreSQL 中，保留操作者与更新时间，保存后按统一调度规则生效，其他账号不受影响。
- **新登记或显式修改的并发上限须为 2 到 256 的整数。** 已登记或已保存的并发 1 可继续使用。只修改派发间隔、Close 阈值或允许使用 credits 时，可省略并发字段以保留当前值。没有保存过调度设置时，并发使用账号登记的初始值，派发间隔默认为 2 到 6 秒。提交的派发间隔须在 0 到 3600 秒之间且最小值不大于最大值。布尔值、小数形式的并发、非有限的派发间隔和空的操作者都会被拒绝。
- **Close 阈值的单位由账号决定。** 百分比账号的单位是 `%`，默认 2，最大 100；余额账号的单位是它实际读到的币种，默认 0。提交的单位与账号实际单位不一致，或账号还没有读到可用的币种时，阈值不能保存。
<!-- wall: {"key": "7e96ce327dba907d"} -->
- **阈值为零时停用自动阈值关闭。** 原生耗尽仍按实际样本展示。阈值设置不授予付费授权，人工 Closed 保持有效。
- **切换账号只改变尚未绑定模型会话的排队执行。** 调用方把这样的执行改到另一个账号时，账号适配器同时改写路由和与路由相关的运行选项，例如 Claude 的 `provider_profile`，避免路由已经改变而配置仍指向旧账号。已经绑定会话的执行保持原账号。

#### 只读目录批次

Home 会话列表、活跃 Resident 和 Resident 状态列表等同步只读入口，在一次列表读取中按需构建账号适配器目录，并复用该次构建结果。因权限过滤而继续读取多个候选页时，所有候选页仍属于同一次读取，不逐 Resident 或逐候选页重建目录。可见性、已有 Session 的实际绑定、显式路由与默认账号选择仍沿各自原有规则执行。

批次作用域内不修改账号配置；嵌套读取复用外层目录，空请求或无需解析账号的请求不构建目录。正常返回或异常退出时释放该作用域，独立线程和后续请求各自重新读取配置，不形成跨请求的陈旧配置缓存。这个作用域只复用账号目录构建，不扩展用户权限，不读取模型回复，也不替代额度观察、运行会话绑定或调度状态的权威来源。

#### 账号列表与详情的请求内事实复用

一次 `ListProviderAccounts` 列表或详情读取使用同一份完整账号观测计算各 Provider 的 `default_routes`，`account_id` 过滤只缩小返回的账号列表，不缩小默认路由候选。默认选择仍调用既有选择逻辑，再解析明确路由；只存在登记、尚未被观测到的账号可以显示，但不据此虚构成已观测候选，也不复制额度、计费范围或排序规则。

AccountMonitor 在本次快照中一次读取注册记录，并批量读取所需订阅账号的登录事实。ISA 在同一请求复用这些事实，公开注册字段仍按当前 caller 的权限投影。登录批读的缺记录与已记录的 `logged_out` 保持可区分；公开投影补齐缺记录时沿用既有 legacy 凭据探测、观察时间排序及并发回读，探测不可用仍返回 `unavailable`。被动 monitor 快照本身不探测凭据。

附着 Server 的入口通过局部 collector 传递本次读取事实；客户端 RPC 通过内部可选 `include_read_facts` 请求返回 `account_facts`，默认 false，旧 `accounts()` 调用的参数与返回形状保持兼容。ISA 内部开启时立即取出并剥离这些事实，公开 ISA 和 Home 不暴露内部事实字段。事实只在本次请求复用，不新增跨请求 TTL，不缓存授权判断；后续请求重新读取事实并按当时 caller 判权，也不承诺注册、登录和额度跨表组成一个事务快照。

账号选择的可选 `registered_accounts` 只替代注册读取：省略时照常查询，显式空集合不回退查询。传入完整注册快照后，选择器仍负责按 Provider 筛选、启用过滤、anchor 计费范围、模型兼容性及额度与负载排序，保持同一选择权威。

#### 额度观察与接单转换

Resident 的持久 intake 是开始新工作的接单依据。Society 的后台观察任务分批读取 Execution 缓存，以实际 Session 绑定优先解析账号。支持的正阈值、正常账号观测、完整新鲜的样本及有限数值均成立且剩余量严格低于阈值，才对未获有效放行的执行者写入带 quota: 来源的 Closed。等于阈值仍可接单；账号摘要中的 reserved 和 used_up 是观测值。

额度观察者在建立订阅、重连、接管或目录整体失效后补查当前状态。正常运行时按账号的额度、登录和候选事实变化、样本到期及实际会话绑定变化定位对象。普通调度计数变化不触发成员扫描。会话变更按会话身份直接找到关联成员，低额账号按相关 Provider 分页核查就绪成员的实际绑定。同一轮按页核对 Family 通知周期，仅为尚未通知的低额成员确定待处理工作。恢复只结束对应周期，发出通知时仍核对当前身份。

Codex 订阅会话结束一次执行尝试时，Worker 在核对本轮原生用量记录的同时提取主会话最新的完整额度窗口。ExecutionService 校验领取权和实际执行路线，按原始采样时间更新账号额度。旧读数、未来时间、已到期窗口、缺少仍生效的窗口及其他额度池的读数不能覆盖当前额度。对话额度不修改主动查询的间隔、登录状态或付费余额的采样时间。因阈值关闭接单的 Resident 在发起自动切换前复核当前账号，已恢复时重新接单并唤醒原队列。Provider 实际拒绝的任务仍须按对应的恢复协议处理。

选择迁移目标时先排除原账号、已尝试账号及额度不合格账号，再按当前 Resident 权限批量筛选候选。模型发现、优先顺序和付费范围只使用可选目标，最终切换仍核对接单与绑定状态。

Scheduler 保留使用已停用账号的排队执行。对 Resident 绑定的订阅执行，明确记录的登录失效或退出也会阻止领取，缺少登录观测时沿正常派发判断。释放旧会话（`agent_session` 的 `release`）不调用模型，领取时跳过登录检查，仍受账号停用、运行时更新、会话绑定互斥和会话控制分区容量限制。Chat 将账号阻塞原因与持久接单开关一起显示，重新启用或登录恢复后，原队列可继续派发。

阈值停用、恢复至阈值、读数失效或缺失、停采导致样本过期，以及有效放行，均只释放观察者此前设置的 Close。写入前在 Resident 锁内复核来源、授权版本、生命周期和实际账号／会话；重新开放后唤醒原队列。人工关闭持续到有权主体重新开放。

Antigravity 因执行时收到额度拒绝而自动关闭接单后，恢复任务读取当前账号的原生 `rate_limits`。按当前模型选择额度组，模型专属组优先于通用组，Gemini 与 Claude/GPT 各自判断。同组已报告的窗口均须在拒绝之后采样、仍然有效且剩余百分比大于零。重置时间到达本身不证明额度已经恢复。恢复时复核关闭来源、账号、会话和模型，重新开放接单并唤醒原队列。该判断不改变人工关闭，也不设置账号级阈值。

准备、提交、领取、续租、运行控制与结果取回均无逐次额度判断。容量、会话互斥、派发间隔与生命周期按原协议生效。已受理的 Provider 轮次沿原身份完成或恢复；真实用量错误保留原错误码。
- **只有额度阈值自动关闭后，人类主动重新打开接单，才临时放行。** 普通打开、重复打开和自动恢复都不产生放行。放行仅适用于该 Resident 在当前账号上的本次低额度期间。额度恢复到阈值或以上、停用阈值、观测失效、额度耗尽、到达额度窗口终点、人工关闭或换号都会结束放行。下次低于阈值时重新自动关闭。Family 门面不向 Router、Steward 传递放行。重开不授予付费权限。
- **手动选择账号与会话交接。** 已受理的历史 compact/visible 路径冻结有界材料并保存目标配置，首条真实输入消费交接材料；当前 preserve 及已受理 native 操作的准备及绑定清理遵循原生命周期合同。显式 Session credits 确认核对人类身份、管理权限、目标账号及本次操作。普通创建与业务执行只消费当前接单状态。[会话账号切换](../routing/session-account-switch.md)

#### 账号级允许使用 credits

`UpdateProviderAccount` 接受可选布尔参数 `allow_credits`，默认未保存时为 false，省略时保留原值，显式 false 撤销账号级允许；非布尔值拒绝。服务端对声明付费 credits 能力的 Provider 的 `subscription_login` 账号返回 `credits_supported=true`。当前只有 Codex 订阅满足条件。Home 仅在该字段明确为 true 时显示开关，保存前按最新账号快照复核这一字段。服务端独立校验，其他账号不能开启。设置沿用原调度设置的权限、持久审计和容量键，不改变账号登记或权限方案。

Home 勾选或取消立即按账号保存 allow_credits，刷新按持久值回显。ListProviderAccounts、UpdateProviderAccount.settings 和 Home 同时返回偏好与 credits_supported。支持的账号明确允许且原生额度确已耗尽时，新鲜、已认证、非陈旧的 credits 样本须满足 has_credits 且余额为正或 unlimited，观察才报告 credits_active。有效时可释放观察者的阈值关闭；原生剩余量、used_up、人工 Closed、计费身份及 Provider 实际结果保持真实。

账号级策略不创建或扩大既有 Session scoped credits 授权；关闭账号级选项不删除旧授权记录，原 Session 继续按其范围、新鲜余额与生命周期合同判断。手动 Open/Close 入口保留，各自接单和放行语义沿用原合同。账号偏好生效以账号观察中的 credits_active 为准，阈值为零时原本就不做阈值关闭。

#### 人类确认本次目标 Session 使用 credits

账号偏好与本次操作的显式 credits 授权分别保存。新 RestartSession 只提交配置，不接受 credits_consent 或要求重投失败输入。已经受理的历史授权操作仍按原幂等键、明确目标账号、人类主体、权限与原状态机续办，同键不同内容拒绝。

Fork 初始化的付费确认由初始化自身持有。人类在正式 `RetryResidentInitialization` 中同时提交刚读取的 `expected_initialization_id`、`credits_consent={account_id,confirmed:true}` 和本次幂等键；账号必须与该初始化的稳定目标账号相同，主体、管理权限、目标账号能力和幂等身份沿用同一显式授权规则。已完成的初始化和已变化的尝试不能复用旧确认；没有确认时不增加额度例外。

确认恢复原创建工作及冻结历史，不调用普通会话迁移，不重发排队消息。创建和首轮前压缩分别只授权当前步骤的唯一 Execution；恢复候选的授权只属于该候选。初始化完成后，授权提升到实际目标 Provider Session 引用，原队列按既有接单状态继续。中断恢复复用同一授权及执行身份，已提交结果只重试授权同步；明确失败后换用新候选时须重新确认，后续 ClearContext、重新开始、换账号和新 Fork 不继承。

授权提交核对人类身份、目标账号支持能力、启用状态、操作和管理权限。后台判断 scoped 放行是否生效时核对实际 binding、账号和指定范围，以及有效 credits 观测。授权不改变原生余额、阈值或账号登记。Provider 返回的认证、余额及限流错误沿原失败协议处理。

授权分两个不可互换的范围。准备阶段只授权本次候选binding、目标账号和唯一Execution；成功提升后，授权绑定到该Resident的binding、目标账号和真实Provider Session引用。读取放行状态时核对范围与 credits 观察；调度和运行不按此样本决定能否执行。后续重新开始、ClearContext、换账号、迁移、Fork或其他Resident不会继承；同一个Resident的稳定binding ID也不能代替具体Session身份。取消、准备失败及回滚不提升目标授权，临时候选例外按生命周期收尾。成功后的控制同步可重试，不能因此重复创建Session。

历史确认已提交候选创建的，按原候选与条件提升回读实际 Session 后绑定授权；同一受理不重复创建。普通配置保存保持首条输入懒建语义，SetIntakeOpen 打开接单与 Session scoped 确认独立。

#### 额度与余额的读取

每个订阅额度窗口 `rate_limits[]` 可携带非空 `quota_group`，表示在同一账号内共同约束一个额度池的窗口。分组由 Provider 适配器拥有：Codex 的 primary/secondary 共用一组；Claude 的 five_hour/seven_day 共用一组，模型专属窗口保留独立组；Antigravity 使用原生 /usage 的分组标题，Gemini Models、Gemini 4 Argon 与 Claude/GPT 互相独立；Kimi Code 的 5 小时、每周及原生月度限制归属同一订阅组。观察失败保留旧样本时也保留分组。未提供分组表示依赖未知，消费者不能仅凭名称、时长或同一账号猜测关联。

这个字段仅供显示同组窗口的耗尽约束，原始 `remaining_percent`、采样时间、过期标记和重置时间照常保留；不改变接单状态或实际失败的恢复规则。历史窗口的审计与展示见 [Token 统计](../usage/token-usage.md) 和 可视化总览。

- **账号观察由 ExecutionService 内的 AccountMonitor 后台线程完成，不依赖任何页面请求。** 它每 15 秒重新读取账号目录并调度各账号观察；调用方请求强制刷新时唤醒调度，但两次强制刷新至少间隔 60 秒。同一账号至多有一个未完成观察，慢账号不阻止其他账号在下一轮刷新；并行池有上限（当前为 32），新增账号随下一次目录读取进入观察。账号目录或数据库暂时不可用时保留已有样本并按轮询间隔重试；单个观察及其错误处理再次失败时只影响该账号，不退出监控线程，也不把失败视作空目录或成功样本。日志只记录账号标识与异常类型，不输出连接串或凭据。

账号观察有独立关闭作用域。停止 AccountMonitor 时先拒绝新观察及后续 usage/认证探测，再取消当前观察持有的 IO，等待监测线程与并行池实际退出；不能仅缩短 join 后遗留线程或子进程。Codex 只取消当前只读 RPC 等待，原生共享服务不受影响；Claude 关闭本次观察连接，账号认证状态 CLI 和 Antigravity 独立 ACP 观察进程由本次作用域终止进程树并回收。独立 daemon 自己拥有的后台观察继续由该 daemon 管理，不取消模型执行、会话、共享服务或登录流程。

HTTP 账号观察（Kimi 原生服务与计费余额）使用可回收的独立短进程，标准 urllib 保持既有代理与 TLS 校验。URL、认证头、正文与结果经私有管道传递，不写 argv 或文件；连接前、DNS/TCP/TLS、响应头及正文读取都在同一关闭范围内。原有请求 timeout 也是短进程结果读取的总上限，超时或取消均回收进程；HTTP 状态、响应正文及超时分类保留，未知不转换成可用。普通业务 HTTP 与真实模型执行不进入该作用域。

取消观察不生成登录、额度或 usage 成功/失败结论，不覆盖已持久保存的成功事实，也不从取消推断登录失效。已进入提交的数据库事务与原子文件写入依既有 owner 完成；关闭不绕过事务、不清空账本或缓存。线程 join 以资源回收完成为准，而非超时后宣称关闭；数据库提交、操作系统进程创建/回收本身发生故障时仍按原错误与恢复语义处理，不伪造关闭成功。

- **额度窗口来自 Provider 自己的接口；主动查询规范由 AccountMonitor 统一拥有。** 按每个账号的主动查询成功时间安排 8 小时期限前 60 秒读取，或在读数之后窗口重置时读取，不再等待整点检查。打开 Home 和手动刷新也提出查询请求。同一账号已发送或发送状态未知的主动查询尝试至少间隔 600 秒，确认未发送的本地失败释放准入，force 不绕过；唯一间隔准入口是 `AccountMonitor.refresh_account`，每账号并发合并。对话携带额度、读取本地缓存不受该间隔限制，也不更新主动查询尝试及成功时间。15 秒监控唤醒不是主动查询频率。调度保护接受最多 8 小时读数，并且不跨越下一次重置。
- **余额来自计费账号的接口。** 每个 ExecutionService 实例内，同一个计费账号每 60 秒最多读取一次，多条执行路线共用这次结果；读取失败才标为过期，不按读数年龄自行过期。余额采集同时更新展示用汇率快照；Web 只读取账号快照。原生余额接口、响应解析和币种规则集中在 `management_portal/execution/providers/balance_adapters.py`。
- **某个账号读取失败只影响它自己。** 失败时保留上一次读数并标为过期，状态为 `unavailable`，错误说明写入 `error`；其他账号继续正常更新。
- **Kimi 订阅额度由原生 OAuth 服务提供。** ExecutionService 先确保账号原生服务可用，再读取 `auth` 和 `oauth/usage`，沿用原生账号的中国区或国际区配置，不启动模型回合、不访问其他账号或模型 API 余额。原生 `usedRatio` 转换为剩余百分比；5 小时、7 天及当前套餐提供的月度总额度、月度编程额度统一进入 `rate_limits`。缺少的可选窗口不伪造为 0 或 100%。额度保护使用已返回窗口的最小剩余比例，样本经统一监控设置为最多 8 小时且不跨越将来的重置时刻，沿用统一 Close 规则。HTTP 成功但原生结果为 `kind=error`、缺少可用窗口或比例格式错误均算读取失败；保留上次读数并标记过期，不能据此改判登录失效。账号登录状态仍只由原生 `auth` 观测决定。
- **声明了原生历史用量能力的账号，另外读取每日 token 用量。** 目前 Codex 从 App Server 读取 `account/usage/read`。成功结果缓存 1800 秒，失败后至少 60 秒再试，结果保存在 PostgreSQL 的 `execution_account_usage` schema 中，服务重启后仍可读取。读取失败时保留上一次的每日用量并标为 `stale`（从未成功读到时为 `unavailable`），同时在 `error` 中记下失败类型和时间（`{code, at}`，`code` 是异常类名）；失败类型变化时服务日志记录一条去掉敏感内容的原因。Home 的用量统计据此点名用量没有更新的账号（[Home Usage Attribution 的 token 统计](../usage/usage-attribution.md)）。没有这项能力的账号不参与，也不会被填成零用量。历史用量读取失败不阻断执行。

#### 用量的账号身份

- **用量记账使用执行实际走的路由确定账号。** 一次执行的账号身份来自它请求中的 Provider 和路由，不使用 Resident 当前绑定的账号。
- **用量中的 `provider` 表示执行来源。** 原生 Provider 使用 `codex`、`claude`、`kimi`、`dsh` 等名称；API 调用使用登记的厂商名，如 `deepseek`、`moonshot`、`openrouter`、`google`、`typesafe`。以厂商名 `anthropic` 记录的 Claude 原生订阅用量归入同 ID 的 Claude 订阅账号，不另外形成一个 Backend；独立 API 账号保持独立身份，不按厂商名或共享账号名合并。

API 账号在账本中同时保留厂商 `provider` 与登记账号 `account_id`。

小时账本、Home 用量图表和按账号筛选的口径见 [Execution usage 的增量记账与归因边界](../usage/token-usage.md)。

### 组件怎样协作

```text
Provider 原生接口 ──读取──> 账号适配器（每个 Provider 一个）
                                  │ 标准执行账号 / 额度样本
                                  v
                          AccountMonitor（ExecutionService 内，每 15 秒）
                            │                        │
                            │ update_account_quota   │ 最新样本
                            v                        v
              Scheduler 保存账号设置、样本及作用域放行
                            │
             Society 观察者 → 持久 intake → Resident 开始新工作
```

- **账号适配器**负责原生账号目录、别名、默认账号、模型目录、额度和用量读取。新增的 Backend 如果提供声明式路由目录，可以直接使用默认适配器 `ConfiguredAccounts`，不需要新建持久化表。
- **列出可选后端时**，一次请求只解析一次适配器与账号映射。按登记顺序将已启用的账号分组，默认路由、本地模型和模型 API 路由共用这份映射。下次请求重新检查目录版本，事务中的变更仍按事务可见性读取。
- **首页账号摘要**按当前用户读取。没有候选账号时直接返回空列表。刷新读取失败时，在写入锁内取当前用户最近一次成功的账号读数并标记过期，保留错误提示，避免较早发起的读取覆盖并发刷新的新结果。
- **AccountMonitor** 定时读取样本，把原始额度样本交给 Scheduler。账号的公开额度观察使用按当前设置计算的 `quota_reserve`，不混入以默认阈值解释的原始 `quota`。声明式路由目录在 ExecutionService 中读取失败会使启动失败，以便重试；Web 的只读目录入口可暂时略过不可用 Provider。
- **Scheduler** 按容量键保存调度设置、阈值、额度观测和 binding 放行，Dev 与 Release 读取同一份持久记录。领取时只使用实际调度条件。

### 接口

`ListProviderAccounts` 另返回 `default_routes`，按 Provider 列出默认路由。

账号接口运行在 ExecutionService 的 Unix socket RPC 上（传输规则见 decision_6ad0384e020d）。人和 Resident 通过 HATG ISA 的 `ListProviderAccounts`、`UpdateProviderAccount` 和 `GetUsage` 使用这些能力（decision_4527448ad07f）；这三条指令由 ExecutionService 执行。

| RPC | 作用 |
| --- | --- |
| `accounts.list` | 返回 `tfi.execution-accounts`，包含 `accounts`、余额展示所需的 `exchange_rates`、持续到读取结束的 `refreshing`、下一次强制读取前的 `refresh_retry_after_seconds`。可选 `force_refresh` 请求立即重新读取。 |
| `accounts.resolve` | 按 `provider`、`backend_route_id` 和运行选项解析出标准账号，返回 `account_id`、`provider`、`backend_route_id`、`capacity_key` 与布尔值 `quota_protection_enabled`（是否支持额度或余额保护）；别名在这里转换。 |
| `accounts.usage` | 返回 `tfi.execution-account-usage`：`accounts` 中每项包含 `account_id`、标准 `provider` 和 `usage`（`status`、`checked_at`，可用时还有 `daily_buckets[{date, tokens}]`，最近一次读取失败时还有 `error`）；`catalog` 列出全部已配置的执行账号和 API 账号，包括用量为零的账号。 |
| `runtime.catalog` | 读取某个账号可用的模型、推理强度和服务等级，见 [Provider Adapter 的统一执行、事件与中断契约](../providers/adapter-contract.md)。 |
| `scheduler.capacity.configure` | 保存账号调度设置。`actor`、`dispatch_interval_min_seconds`、`dispatch_interval_max_seconds` 必填。可选的 `max_concurrency` 须为 2 到 256 的整数。省略 `max_concurrency` 或 `close_threshold: {value, unit}` 时保留对应的当前值。 |
| `scheduler.quota_overrides.configure` | 按 binding 同步 binding 例外，规则见下文。 |

`accounts.list` 中每个账号包含：

| 字段 | 含义 |
| --- | --- |
| `account_id`、`provider`、`backend_route_id`、`billing_account_id` | 账号身份。`provider` 与 `backend_route_id` 对调用方是不透明的值。 |
| `max_concurrency`、`dispatch_interval_min_seconds`、`dispatch_interval_max_seconds` | 当前生效的调度设置。 |
| `close_threshold` | `{metric, unit, value, supported}`：`metric` 为 `percent` 或 `balance`；`supported` 为假时这个账号暂时不能设置阈值。 |
| `quota_reserve` | 账号额度观察，包含 status、remaining、fresh、complete、close_threshold、threshold_enabled、used_up、credits_active、原始比例或余额及采样时间。接单状态由 Society 单独保存。 |
| `rate_limits` | 额度窗口数组，每项包含 `id`、`label`、`remaining_percent`（未知为 null）、`resets_at`、`observed_at` 和 `stale`。 |
| `credits` | Codex 的原生 balance、has_credits 和 unlimited；未知金额为 null。旧样本可供展示，有效放行按账号偏好或 Session 授权的范围和有效观测判断。 |
| `balance` | 关联了计费账号时的余额读数：`metric_kind`（`balance` 或 `availability`）、`status`、`display`、`amount`、`currency`、`updated_at`、`stale`、`source_account_id`、`billing_url`。零余额保留为零，未知不填零。 |
| `status`、`error`、`refreshing` | 最近一次读取的结果。 |
| `capabilities` | 这个账号是否可以修改调度设置、是否可以查看 Resident 明细。 |

Resident 记录中的放行策略包含 `binding_id`、正整数 `revision` 和布尔值 `enabled`。阈值放行使用 `threshold_scope` 记录账号 `account_id` 和已知的额度窗口终点 `valid_until`（无终点时为 null）。独立的付费授权使用 `credits_scope`，其中包括账号、操作和唯一的执行或 Provider 会话。两种范围互斥，无范围的旧记录不生效。

### 相邻 Design

- ExecutionService 的组件、进程和传输：decision_25eb93d803a4。
- Scheduler 的容量分区、领取顺序和租约：decision_8ac0b5a6c0e5。
- Home 页用量统计与展示口径：[用量展示与归因](../usage/usage-attribution.md)。
- Codex 新会话的账号选择、已有会话的路由与故障切换：[Codex 账号路由](../routing/codex-account-routing.md)。
- Resident 按账号批量打开或关闭接单：decision_2a3ff353165c。
- 执行账号的数据库登记、页面内登录、Portal 管理的“AI Backend”分栏：[执行账号登记](backend-registration.md)。

格式名与版本须精确匹配当前规范值，校验规则见 decision_86aed2f0e8c7；本篇同时校验各字段和结构版本，不接受历史前缀或其他版本。

### 同一 API 的多 Harness 展示

保存模型 API 时，Execution 按声明协议自动补齐兼容路线（[AI 执行账号登记与管理页：Provider、执行账号与模型 API](backend-registration.md)），已有路线优先复用。Home 的展示 owner 按 billing_account_id 把多条路线合为一个 API 行，使用一份余额；Society 的 API 节点详情跨这些路线汇总可见 Resident。执行账号目录、容量键、历史账本与逐路线调度设置不因此合并；订阅账号继续独立显示。Home 的 API 投影身份不可用作执行账号调度写入的目标。

#### 接入测试等待原因

接入测试展示实际队列等待原因；账号额度与余额从对应账号观察读取。刷新建议只影响显示，不重提 Execution 或发送模型测试。

### 统一账号选择

项目 Resident、私人 AMA 和普通 Family 的成员、Router、Steward 在首次执行时统一选号。尚无会话、未指定账号且后端没有隐式服务路线时，从该 Resident 有权使用的同后端订阅中选择符合模型要求且接单开放的账号。私人助手还须满足本人使用权限。没有可用订阅时保留输入并重查。既有会话和已指定的账号保持原有策略，不自动启用按量计费的 API。

已受理的输入在提交前暂时没有可用账号时，Society 保留原消息和执行标识，60 秒后重新检查该 Resident。单次唤醒和服务启动恢复都安排这项检查。Family Router 或 Steward 等待配置账号、取得使用权时也遵循此规则。每次检查仍核验当前账号、权限和执行归属，绑定成功后停止等待。

设置并发、读取或更新额度时，全局账号 ID 优先于同名路线别名。自动选择只采纳与当前登记的账号 ID、Provider、路线、账号种类和计费范围相符的观察。登记变动后，过时的观察不能替新账号取得资格。其余候选仍按原规则选择。

执行准备负责确定账号。账号的稳定 ID 和 Provider 内的路线名各自有独立的含义。先在同一份登记目录中按 Provider 和路线确定来源账号，随后按来源账号 ID 判断计费范围。显式指定的路线已失效时保留待处理工作，不能退回任意订阅。未绑定且允许隐式选择的请求才可采用默认策略。

已绑定的原生会话对 Provider 和路线拥有决定权。空路线也可代表已登记的服务账号。使用权检查、额度观察、Family 恢复、调度及用量记录都沿用这份归属。调度读取已准备好的请求时使用保存的路线，不能因账号负载变化重新选择。直接 Model API 的路线标识 API 本身，映射到共享账号时仍按 API 检查使用权。

账号选择是 Execution 的独立策略，输入为后端、模型/推理强度、账号种类及计费范围和账号观察；不负责修改 Session。Resident 执行设置的 account_selection 只有 auto 和 fixed。auto 不代表某个优先账号，fixed 才是明确固定账号。已有明确路线且无自动选择意图的 Resident 保持固定，已有 Session 不在升级时重建。

新会话从已启用并符合运行器、账号种类和计费范围的账号中选择；订阅已确认登出或登录过期时排除。新鲜目录用于模型与推理强度兼容性，未知额度和陈旧余额不排除候选。Provider 的真实认证、模型和计费错误按实际调用返回。固定账号及有效会话维持原绑定。

自动选号、后端推荐与换号共用订阅额度排序。已耗尽或触及关闭阈值的订阅不作为自动目标。优先使用有可靠余量的账号，多窗口按最低剩余百分比比较。优先有空位的账号，随后按剩余百分比从高到低、负载从低到高、稳定账号 ID 排序。未确认余量的订阅仅作后备，已授权且激活的 credits 排在最后，不新增付费授权。迁移还要求新鲜完整的额度、空位并满足迁移门槛，用户明确设置的账号顺序在合格候选中优先。API 与服务账号沿用原计费范围和负载规则。负载按活动与排队数除以并发上限计算。Scheduler 继续执行并发与派发间隔。切换计费范围需要显式配置允许的候选组合。

余额查询是 API 的可选观察能力。已配置连接的成本归属和权限独立核对，普通启动不要求可测正余额。

现有会话有效时保持实际绑定，不能因其他账号余额更大而迁移。出现真实 Provider 用量失败且启用故障切换时沿现有 RestartSession 幂等、等待在途工作、事务回滚流程保留有效上下文；自动路径使用 preserve，不能静默 compact、fresh 或重新投递结果不确定的业务。仅原有失败输入恢复规则可恢复已确认失败的输入。没有完整保留能力时保持原会话并报告等待原因。

新会话按 Resident 选择的 Provider、模型、账号模式和计费范围解析账号。已有会话沿用绑定。自动切换先在同类别内按设定的账号顺序寻找支持当前模型且满足额度条件的账号。允许跨模型时，再依次检查显式配置的“账号类别 · 模型”组合。保存设置不会重绑当前会话。

原生账号已有路线但尚未绑定会话时，只有 `account_selection=auto` 且 `auto_switch_on_quota=true`，接单检查和新会话才可自动改选账号。固定账号或关闭自动切换时沿用指定路线。已有会话以实际绑定为准。首次未指定账号时仍可按默认规则选择。

接单检查允许自动改选时，按当前账号观测复用新会话的权限、计费范围、模型、推理强度和额度选择规则。保存的路线限定计费范围，有合格账号时按选中账号判断接单。没有合格候选时保留原路线的额度检查。接单检查不写入账号选择，也不授权使用 credits。

#### Resident 的额度自动切换开关

手动切换账号提交后，Society 用新绑定立即复查原有的额度关闭。若原输入因 Provider 拒绝而排队，复查沿用该次拒绝的恢复记录。新账号可接单时唤醒原队列；目标额度仍不足或人工暂停时保留关闭状态。

来源与目标分别设阈值。总开关开启时，当前账号新鲜的剩余额度严格低于评估阈值（默认 3%），提醒 Steward 决定是否换号。同一次连续低额只提醒一次；有效读数恢复到阈值或以上后重新计次。目标账号必须有新鲜且严格高于候选阈值（默认 15%）的剩余额度。等于 3% 不触发默认提醒，等于 15% 不具备默认候选资格。已有接单开关、额度保留放行与实际失败记录各自沿用原语义。

执行者可通过版本化设置保存真实用量错误的切换策略。真实 Provider 返回用量限制且原输入已确认为可恢复失败时，恢复 owner 读取执行者显式的切换设置、已试目标及幂等意图。按配置核对同类模型能力、负载、计费范围和显式配置的候选组合，使用正式 RestartSession 并保留原输入与上下文边界。没有候选或迁移失败时保留原错误和人工处理入口。过期、未知、低读数及已受理的成功回执均不能启动这次恢复。

手动选择沿用 Runtime Settings / Session 的管理权限与上下文能力。取消手选保留原消息和原会话；历史回执不触发新会话弹卡。

#### Antigravity 目录与查询会话

页面模型目录、能力与套餐读取只返回已保存的 ACP 原生快照，不按 5 分钟过期启动 ACP；每日后台 tier 采集独立调用 ACP authenticate，不创建模型会话。正常业务会话建立或加载时顺带保存目录和 tier；获准的 usage 查询也顺带保存这些信息。usage 使用独立于业务的专用原生会话：首次 session/new，随后持久保存 ID 并 session/load。加载失败保留查询失败，不在同次操作中自动新建替代会话。业务会话不被插入 /usage。新账号尚无快照时目录保持未知，等获准查询或正常执行提供原生事实。

#### 主动查询持久准入与每日订阅资料

`AccountMonitor.refresh_account` 是主动额度查询入口，唯一 600 秒判断在 `AccountObservationStore.claim` 的 PostgreSQL 原子写入中；已发送或发送状态未知的失败消耗尝试，确认未发送的本地失败释放准入；跨进程、Dev/Release 与重启共享。`execution_account_observations.read_state` 保存主动尝试、成功时间和脱敏读数。进程恢复后继续按原成功时间判断 8 小时/重置过期，不因重启自行查询。Claude 原生服务仅合并进行中的任务，不再另设 60/180 秒计时。

订阅套餐资料是独立数据产品：由统一每日 RunScript 入口采集，经数据库按北京时间自然日准入并在 `execution_account_observations.observations` 中保存套餐观察；每小时账号监控不承担套餐定时采集，不调用模型、不作为 usage 成功或尝试、不改变 usage 的 10 分钟判断。Codex 使用 `account/read.planType`，Claude 使用 `auth status --json` 的 `planTier/subscriptionType`，Kimi 使用 `oauth/userinfo.userInfo.userLevel/userLevelName`；Antigravity 每日直接读取 ACP authenticate 响应中的 tier；页面展示仍只读已保存事实，保留原 observed_at。失败保留之前套餐并标 stale，日志不保存账号敏感字段。

Codex 刷新卡直接提取既有 `account/rateLimits/read.rateLimitResetCredits`，不增加原生查询；availableCount 为权威次数，credits=null 表示未提供明细，列表可能不完整。仅保留卡片 id、resetType、status、grantedAt、expiresAt、title、description。未提供次数保持未知，不推断为零。读取与展示均不兑换卡片。

套餐资料成功后在同一北京时间自然日内复用，跨日允许再次采集，不使用滑动 24 小时间隔。失败保留旧资料、记录失败并释放本次套餐准入，允许下一次手动或每日统一入口重试；不通过每小时账号监控自动重试。采集只读身份/套餐接口或本地 ACP 快照，不查询 usage，不改 usage 准入时间。每日入口依次执行 tier、离线 usage 增量统计、reset 卡到期提醒，机制见 [Execution usage 的增量记账与归因边界](../usage/token-usage.md)。

Antigravity 查询会话复用遵守 ACP LoadSessionResponse：session/load 可返回空对象，不要求重发 sessionId 或模型目录；沿用请求中已持久保存的会话 ID。加载响应没有模型配置时保留旧目录，仍可执行已广告的 /usage，不把目录缺失误判成额度读取失败。回归假服务须模拟加载不返回 ID，并覆盖无目录响应。

### 原生默认 Provider 配置

Codex 订阅账号的原生 `config.toml` 由 Codex App Server 管理，Portal 不维护第二份配置正文。管理员通过 `GetProviderAccountConfiguration` 读取受限摘要和原生版本，再以 `UpdateProviderAccountConfiguration` 修改 `model_provider`；已有自定义定义与内置 `openai` 是有效目标。原生版本同时用于写入比较，其他键与原有定义保持原样。默认值修改不改变账号登记、额度、账号路由或已持久化的会话身份，不重启进程，也不发模型请求。新建会话使用更新后的默认值，已有会话继续按自己的原生 Provider 恢复。定义清理须另核历史引用，不能把默认值更新当作历史会话迁移。

#### Kimi 原生账号进程的独立托管

每个非共享 Kimi 账号对应当前实例清单中的 `kimi-account@<account_id>` 服务，使用登记账号的原生目录和独立回环端口。进程运行官方 `kimi web`，同时承接该账号的对话、登录状态、套餐资料和额度查询。服务由操作系统独立托管并自动恢复，生命周期不依赖 Execution、Society 或页面服务；应用发布和重启不结束账号进程。账号宿主在每次启动时重新保存 PID、创建时间、端口和版本，客户端按账号目录及进程创建时间核验归属，不复用已退出进程的旧 PID。

对话入口和只读查询共用同一启动入口与账号启动锁。账号进程缺失时登记并启动服务，等待原生 HTTP 就绪后继续；只读查询不创建模型 session。已有进程探测失败时保留该进程并报告失败，不据此创建第二份服务或重启可能仍有对话的进程。旧式由应用服务启动的账号进程仅在原生会话明确空闲时迁移，有活动回合则继续复用，稍后重试迁移。配置升级、主动重启和删除账号同样检查活动回合，并通过服务管理器停止已托管进程，避免自动恢复与主动停止相冲突。

usage 仍经统一的每账号 10 分钟准入；服务启动、就绪探测和登录状态预检属于本地准备，已确认未向额度上游发出的失败释放本次准入。真正发出查询或发送状态未知的失败保留间隔。按账号到期时间查询、8 小时有效期、主页手动刷新与被动读数规则保持一致，页面不显示下次可查询倒计时。

### Codex 各额度池的观察完整性

Codex 的账号级额度观察取自主 codex 池的 primary/secondary；展示与历史日志则保留 account/rateLimits/read 中 rateLimitsByLimitId 的所有原生池及各自 primary/secondary。主池沿用 primary、secondary 窗口 ID，额外池使用 <limit_id>/<window>，同时保留 quota_group、原生 limitName 组成的标签、时长、剩余量、重置时间和实际观察时间。顶层 rateLimits 只补充 by-id 未返回的池，不覆盖 by-id 同名池。缺失窗口不生成零值；返回窗口比例非法时显示未知。模型专属池耗尽不能据此把整个账号主额度判为耗尽。

Claude 保留原生 CLI/SDK 返回的账号窗口、Sonnet/Opus、Fable 和额外用量。执行账号按 5 小时、每周、Fable 每周的顺序提供窗口，其他实际返回的窗口排在其后。仅有周额度、五小时窗口缺失或既无读数也无重置时间时，五小时行不适用。有重置时间但缺读数时保留该行。Max、Ultra 及已观测到 Fable 周额度的订阅保留 Fable 行，缺值时显示未知。未到期的实际读数可在采集失败时作为陈旧值显示。Kimi 保留 limit5h、limit7d 及套餐实际返回的 monthTotal/monthCode，月度窗口未返回不生成零值。Antigravity 按原生 /usage 的分组和窗口标签保留额度，Disabled 不转成零额度。页面摘要可以收敛显示，完整详情与日志保留返回的全部窗口。

### 原生重置时间的校验与到期执行

四类 Provider 的额度窗口进入监控后，统一以 UTC epoch 秒记录 resets_at。接受有限正数秒值、带显式时区的 ISO 时间以及原生英文 UTC 分钟格式；布尔值、NaN/Infinity、越界值、现代毫秒值和没有时区的字符串均保留为未知，不猜测单位或本地时区。Codex、Kimi 和 Antigravity 适配器也在原生解析处使用统一校验；Claude CLI/SDK 响应在监控边界统一校验，无需为了此次改动重启 Claude Provider 服务。

窗口日志保留 reset_time_semantics=scheduled_endpoint_not_proven_reset_event 及 reset_time_precision_seconds。分钟格式保留 60 秒精度，不当作秒级精确事件。该字段只说明计划终点，历史实际重置仍须另有原生事件或有界前后观测证明；终点移动本身不证明发生了重置。

查询返回的账号调度窗口已到期而终点仍未推进时，标记 quota_reset_not_advanced 和陈旧状态，不推进主动查询成功时间，继续经唯一 10 分钟准入口重试。调度读数保留已经过去的 valid_until，不能因过滤掉过去时间而重新延长有效期。已知账号主窗口优先决定调度有效期，模型专属额外池过期只将其窗口标陈旧，不能误失效账号主池。失败响应没有窗口字段时继续保留上次窗口，不用人为添加的空列表覆盖历史。旧读数可见、陈旧样本只可释放观察者设置的 Close，不把到达重置时间等同于额度已恢复。

### Claude 刷新卡的原生只读观察

Claude 刷新卡读取接在既有已准入的 /usage 观察完成之后：Execution 适配器按该账号原生 CLI 读数的 observed_at 识别一次观察，同一读数只获取一次权益，不增设分钟级计时器。只读 GET 固定为 https://api.anthropic.com/api/oauth/usage?cedar_ember=1&skip_spend=1，复用登记 account_dir 中由 CLI 管理的 .credentials.json；登录及 token 刷新仍由原生 CLI 完成，观察器不保存凭据、不实现刷新流程、不创建模型会话、不调用兑换。请求及读取可取消，禁止 HTTP 跳转，凭据与原始响应不进入账号日志。

成功响应中 cedar_ember 缺失、null、空字符串、空对象或 grants 为空，刷新卡次数明确记 0；eligible=false 时没有可用次数。HTTP/认证/JSON/字段校验失败保留旧值及原观察时间并标 stale，从未成功则不可用，不能按空白成功处理。此规则只适用于 Claude 已成功返回的权益响应；Codex 未返回权威 availableCount 仍保持未知。

grants 中 resets_left 计剩余刷新次数，可用次数汇总有效期内、已生效且未暂停的权益；usable_now=false 可能只是尚未触及额度上限，不抹掉已持有的次数。保留原生 grant id、label、type、starts_at、ends_at 和剩余次数，规范化为 id/title/resetType/startsAt/expiresAt/remaining_count。已使用、过期、未生效或暂停的权益保留明细状态。Home 详情整框悬浮显示次数与有效期，次数为 0 也显示；查询日志保存脱敏明细，现有七日到期提醒复用这些数据。

Antigravity 刷新卡规则：仅当原生 ACP /usage 成功返回可解析额度窗口时，接口无卡片字段按零次处理；refresh_cards 保存 status=observed、available_count=0、cards=[]、source=antigravity.acp/usage 及 basis=native_field_absent_as_zero，保留实际原生观察时间。读取失败或未提供 /usage 时保持失败，不造零；不对历史缺项补写零。该规则随既有额度读取执行，不额外查询。Home 显示零次数，脱敏日志保留依据。Kimi 官方公开说明及当前原生返回未发现刷新卡机制，加油包属于额外用量；尚不把缺字段当作已测得零卡。
