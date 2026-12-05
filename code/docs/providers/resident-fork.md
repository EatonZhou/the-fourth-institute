# Resident Fork 的上下文继承与 Provider 选择

Resident 是 Portal 中可以长期工作的 AI 节点；一组有协作关系的 Resident 组成一个 Lineage。Fork（派生）是从一个已有 Resident 创建新 Resident 的操作：新 Resident 有自己的身份、对话、模型会话和工作目录，同时按用户选择的方式带上来源 Resident 的一段历史。用户常用它来分出一条独立的尝试路线，或让新成员带着前面的讨论接手工作。

本篇说明 Fork 从哪里发起、有哪些方式、新 Resident 得到什么、历史怎样选取和交给新的模型会话，以及系统怎样记录来源。新 Resident 之后每一轮输入怎样组装，见 decision_c616d197abbb；Resident Folder 与工作区的目录结构见 decision_ccb99a00eebd 与 decision_8838269736d3；`ForkResident` 指令的调用格式见 decision_d19b9909a674。

## 基本概念

| 名称 | 含义 |
| --- | --- |
| 主 Agent 与 trace | 每个 Resident 有同 ID 的主 Agent 和独立有序轨迹；轨迹引用不可变 Segment。不同轨迹可共享内容引用，追加或替换各自的引用互不影响。 |
| 有效上下文 | trace 中最近一次压缩、明确清空或上下文重启边界之后的内容。没有启动过模型会话的 Fork，从自己的已建立轨迹取得上下文。 |
| 直接来源与上下文来源 | 直接来源是新 Resident 在目标 Lineage 中派生所依托的节点；上下文来源提供被引用的内容。跨 Lineage 的“从这里 Fork”允许两者不同。 |
| 轮次 | trace 中一次独立用户输入及其后续回答、工具调用和结果；已知属于同一 Provider 轮次的追加输入归入同一轮。随其他输入送达的背景消息按其持久 `released_with` 关联归入承载轮次，不单独计轮；其余缺少 Provider 轮次记录的用户输入仍按 trace 用户输入边界选择。它不在 Resident 来源表中重复保存。 |
| 上下文交付 | 把目标 trace 中选出的内容送入新模型会话的操作；执行请求可携带临时上下文参数，接收结果由 AgentData 的运行记录保存。 |

## 从哪里发起 Fork

画布节点「+」、分支表单和 `ForkResident` 使用原有 Fork 机制。消息菜单保留「Fork from here」及分叉到其他 Lineage；跨 Lineage 时，直接来源与上下文来源分别校验。表单可选择完整上下文、压缩继承、最近 N 轮，以及目标 Provider 和账号。未指定方式时使用 full。空白创建仍使用独立的 CreateResident。

Fork 创建新的 Resident 身份和独立 trace，冻结所选上下文；需要原生空会话创建或首轮前压缩时沿原初始化队列执行。创建不会投递业务消息，工作由后续真实输入开始。

## Fork 方式

`fork_mode` 接受 full、compacted、recent、message。recent 必须同时给出正整数 recent_rounds，其他模式不接受轮数；message 使用 message: {message_id} 指定有效用户消息截止点。继承范围由原 Fork 的 Segment 选择机制确定，不按字符数或最近三轮截断。

| 方式 | 继承范围 | 交付 |
| --- | --- | --- |
| full · 完整上下文 | 来源当前有效模型窗口，含工具调用和结果 | 首次输入复用原 Fork 上下文种子；目标采用自己的规则与身份 |
| compacted · 压缩继承 | 冻结完整窗口，在目标完成首轮前压缩 | 未完成压缩时普通输入排队，失败沿原初始化入口恢复 |
| recent · 最近 N 轮 | recent_rounds 个最近用户轮次及其所有回复、工具过程 | 以相同 Fork 投递机制送达选定窗口 |
| message · 从这里分叉 | 截止所选用户消息的上下文 | 保留精确消息截止点，支持另选目标 Lineage |

同一机制支持 Fork 时选择目标 Provider、账号。目标能力或冻结上下文不满足要求时明确拒绝，不静默降级为摘要或空白会话。

账号切换使用 `RestartSession(context_strategy=preserve)`，复用完整 Fork 的有效上下文校验和首次输入投递；保留当前 Resident 身份及其已有 trace。只修改当前账号的模型或 effort 时使用 UpdateResidentSettings，沿用原会话。

## 设计点

### 创建结果

- **每次 Fork 创建一个新的普通 Resident。** 它有新的 `resident_*` ID，加入来源所在的 Lineage，谁能管理它由权限系统按它在该 Lineage 下的位置判定（decision_b820faf42218）。系统中没有 Fork 类型的 Resident，之后的对话、权限、队列、目录和删除都按普通 Resident 处理。
- **Family 门面不能作为来源。** `ForkResident` 报冲突“Family 门面不能 Fork；请 Fork 具体的成员”（decision_44cf587c1721）。
- **新 Resident 的名称默认为“<来源名称> · 分支”。** 调用者提供 `title` 时使用它，之后可以随时改名。
- **Lineage 展示来源关系。** 新节点出现在直接来源附近，图上的 `inheritance` 连线由 Resident 派生事实生成。同一直接来源与上下文来源在派生记录中维护，图边不另存一份可以独立修改的来源真值。移动 Resident 可以改变当前图拓扑，历史来源证明仍按真实创建事实保留。
- **新 Resident 的对话由自己的 trace 投影。** 创建时冻结来源所选有效窗口的不可变 Segment 引用；之后来源继续工作或压缩不改变子 trace。各方式按所选窗口共享同一 trace 规则，交付与存储使用相同的冻结引用。
- **新 Resident 有同 ID 的独立主 Agent 和自己的 trace。** 登记成功前建立 Agent 与普通可为空的 trace。冻结范围内的不可变片段通过引用共享；之后新内容及当前版本转换只作用于自己的 trace，来源片段的原作者不变。例如来源 A 为 `[1, 2, 3, 4]`，在第 3 段处 Fork 出 B，B 新增一轮后可以为 `[1, 2, 3, 5]`，A 仍为 `[1, 2, 3, 4]`。Portal Fork 的主 Agent 不通过 `parent_agent_id` 表达来源，该字段只属于 Provider 子 Agent 的直接父级。

### 页面创建后的视图

- **页面内收敛创建结果。** Portal 的侧栏、分支表单、节点快捷菜单与 Chat 消息入口在创建成功后取得目标 Lineage 的最新状态，更新已挂载的 HATG 图并定位新 Resident。更新图和切换目标在当前页面内完成，不重新加载整张页面；未参与创建的面板和用户的页面状态保持不变。页面上的 `new session` 虽调用 `CreateResident`，也使用同一视图更新方式。
- **Fork 成功后打开新 Resident 的 Chat。** 从画布节点「+」、快捷菜单、分支表单、侧栏或 Chat 消息发起 Fork，创建成功并通过 `GetLineage` 取得包含新节点的 Lineage 状态后，选中新卡片，并通过统一对话导航在当前页面打开新 Resident 的 Chat。仅悬停打开菜单、创建尚未完成或创建失败时保持原对话，不提前切换。画布上的 `new session` 创建空白节点后仍只选中新卡片，由用户点击卡片打开 Chat；侧栏的 `new session` 仍直接打开新对话。
- **创建成功与页面定位分别处理。** 指令已创建 Resident，但返回的 Resident ID 或目标 Lineage 状态不完整，或页面随后无法定位新节点时，页面提示“已创建，但暂未定位”，保留当前页面供用户刷新查找；不能把它当作创建失败再自动提交一次。只有创建指令本身失败，才报告创建失败。

### 运行设置与账号

- **相同 Provider 的新 Resident 继承来源当前生效的运行设置。** 包括模型、推理强度、服务等级、权限预设、Harness 功能、初始指令、子 Agent 和协作模式。创建时经唯一设置 owner 读取，目标账号适配器校准后写入新 Resident 自己的数据库配置；之后双方独立修改。注册完成的 Resident 不读取 `runtime/settings.json`、顶层模型字段或旧 `runtime_settings` 副本来决定当前设置。
- **切换 Provider 时，模型与专用参数由目标 Provider 确定。** 通用 Prompt、Harness 和授权范围继续继承；模型、推理强度、服务等级、协作模式和后端协议选项使用目标的默认配置，再由所选账号校验。目标不支持的子 Agent 开关关闭，权限预设按目标能力校准。来源 Resident 的账号、设置、会话和轨迹保持不变。
- **Fork 继承 Resident 自身的权限预设。** 发起者的工作区权限不改写子 Resident 的运行权限；发起者对来源、目标及设置的操作权限仍独立核验。
- **Provider 与账号是独立的 Fork 选择。** `provider` 省略时沿用上下文来源的 Provider；相同 Provider 且省略 `account` 时继承来源实际账号，显式账号由目标 Provider 解析。跨 Provider 时不携带来源账号，使用指定目标账号或目标默认账号；Model API 要求选择已登记的 API 账号。无效 Provider 或账号在提交新 Resident 前报错。

显式 `settings` 覆盖按目标 Provider 校准后的来源有效设置；跨 Provider 时先移除来源的 model、reasoning_effort、service_tier、collaboration_mode 和 backend_options，再按目标能力映射权限预设，无法映射时使用目标默认，不支持的子 Agent 关闭。跨 Provider 的 prompt_context 只携带 system_prompt。

`reporting` 省略时复制上下文来源的有效策略，指定时采用该对象。额度切换策略重置为初始值。配置在冻结创建请求前完成校验，随身份提交。新 Resident 的工作摘要为空，`resident.md` 从上下文来源复制一次，之后各自独立修改。

### 工作区

- **新 Resident 总是有自己的自有工作区，并从那里启动。** Portal 为它创建新的 Resident Folder 和自有工作区。
- **来源的其他工作区绑定被一并复制。** 额外绑定列表全部显式复制，不按用途或交接来源筛选；来源自有 Workspace、Resident Folder 和 Lineage Folder 不作为继承项。复制绑定不复制外部目录。跨 Lineage 消息 Fork 使用所选上下文来源的额外绑定，不混入目标父节点的绑定；新 Resident 的自有 Workspace 始终按目标位置计算。
- **需要隔离的代码副本时，用工作区交接。** 例如为多个 Fork 出的 Resident 各准备一份独立的 Git worktree，使用 decision_7ef392b5f60d 的交接方式。

### 上下文窗口的选取

从来源 Agent 的 canonical trace 选择有效窗口，遵守已有压缩和清空边界，不从页面投影重建历史。full 选择整个有效窗口；recent 按 recent_rounds 个用户轮次选择，保留每轮的全部回复与工具过程；message 依据来源用户消息的持久关联选择截止点。缺失或无有效正文的压缩片段须明确拒绝；可证明尚无上下文的来源允许空 trace。

创建时冻结有序 Segment 引用，建立独立子 trace；来源继续工作不会改变已冻结窗口。跨 Lineage 消息分叉可指定 context_source_resident_id，分别验证直接来源、上下文来源和目标权限。Provider 会话或 Chat 投影都不能覆盖冻结的选择。

账号切换等待当前工作结束后校验本 Resident 的有效窗口，并保留原 trace。新绑定通过同一 Fork 种子读取这份完整有效上下文；切换配置不引入额外摘要，也不重写历史。

### Fork 后的 Chat

- **Chat 只显示新 Resident 自己轨迹中的消息。** 完整上下文从来源最近一次压缩开始，来源在这次压缩之前的对话不在子轨迹里，也就不出现在新 Resident 的 Chat 中；压缩片段本身不是聊天消息。例如来源刚自动压缩完就被 Fork，新 Resident 的 Chat 只有压缩之后的一两条消息，模型继承所选 Fork 方式确定的有效窗口；压缩继承先完成目标压缩。
- **历史开头显示继承卡片。** Chat 加载到最早一页时，在第一条消息之前显示一张卡片，写明从哪个 Resident Fork 而来、Fork 方式和时间；消息 Fork 的上下文来源与直接来源不同时，另写上下文来源。卡片说明继承了什么：以来源哪个时间的压缩开头，之后有多少条继承的消息显示在下方。之后清除过上下文时，卡片说明继承的上下文已被清除。
- **窄 Chat 中卡片保持可读可操作。** 来源长标题、上下文说明和按钮文字随面板宽度换行，不横向越出卡片或裁掉文字；内容超出高度时随消息区纵向滚动，来源名称链接和压缩摘要入口仍可点击。
- **压缩摘要按需展开。** 继承的窗口以压缩开头时，卡片提供“查看压缩摘要”。展开后读取并显示压缩中可读的用户与 Agent 消息，不显示来源会话的指令；Provider 加密保存的摘要（例如 Codex 的远程压缩）只说明无法显示。
- **来源名称链接到 Fork 位置。** 调用者能看到来源时，卡片中的来源名称是链接，打开来源的 Chat 并定位到 Fork 时最后一条继承的消息；消息 Fork 由上下文来源的名称定位到所选的用户消息。卡片不为此另设按钮：继承的消息已经显示在卡片下方，跳转只用于查看来源在 Fork 之后的对话。看不到来源时，卡片只显示来源 ID，不提供链接。
<!-- wall: {"key": "2118689397d263ea"} -->
- **来源与新 Resident 在浏览器中各自保存消息和订阅。** 两者收到同一消息 ID 的事件时正文互不覆盖；发给另一个 Resident 的操作回执被拒绝；关闭新 Resident 的订阅不影响来源的订阅。
- **卡片的事实来自对话快照。** `GetConversation` 为 Fork 出的 Resident 返回 `inheritance`（decision_2fe6fd5367fb）：来源与方式来自 `society.residents` 的 Fork 来源列；继承范围来自 AgentData 在创建时写下的 forked 回执，即子轨迹的前 N 个片段；压缩正文只在 `include_inherited_context=true` 时读取。

### 启动指令

- **Fork 不带走来源会话的启动指令片段。** Portal 在模型会话开始时注入一次性启动指令（Portal 核心规则，见 decision_c616d197abbb），它在 AgentData 中是一个单独的隐藏片段。Fork 挑选窗口时跳过这类片段，避免新 Resident 把来源会话的启动内容当成自己的。已经被压缩进压缩片段 `replacement_history` 的启动内容无法单独分出，会随压缩结果一起继承。
- **新 Resident 的第一轮带有自己的启动指令。** Fork 出的 Resident 开始自己的模型会话，第一轮和普通新会话一样注入 Portal 核心规则（`<portal-system-prompt>`），并按 Provider 的首轮规则附上 `<resident-identity>`。来源曾经压缩过时，压缩结果里继承的那份启动内容仍然保留，新 Resident 自己的这份在它之后出现。
- **新 Resident 每一轮都带有自己的运行身份。** 每轮输入开头的 `<resident-runtime-identity>` 写明新 Resident 自己的 ID 和所在 Lineage。
- **运行身份属于当前输入。** 已冻结片段保留原文和角色；新 Resident 的身份与授权随当前输入独立传递。

### 来源事实与运行状态的归属

| 信息 | 保存位置与用途 |
| --- | --- |
| 来自哪里 | `society.residents` 的 Fork 来源列：source_resident_id、context_source_resident_id、forked_from_at、fork_mode；recent 另保存整数 recent_rounds，消息 Fork 另保存 source_message_id。 |
| 继承了什么 | 目标 Agent 的 trace 中有序 Segment 引用。内容原作者保持不变；没有第二份 Resident 初始化材料表。 |
| 原始会话、轮次和消息时间 | AgentData 的消息、执行与 Provider 会话事实。来源表不重复存这些数据，也不保存 Codex 专用来源字段。 |
| 首轮历史是否送达 | 当前目标 Provider 会话中本 Agent 的输入接收记录，以及 Provider 导入记录。Lineage 不保存对应镜像标记。 |
| 初始化与切换状态 | Fork 初始化沿原创建/压缩生命周期记录；账号切换由 session_restart 记录操作 ID、目标、配置结果及清空边界。待交付上下文来自 canonical trace，不保存第二份短摘要。 |

运行代码和派生记录只使用 full、compacted、recent、message。recent 必须有正整数轮数，message 必须有可核验的用户消息截止点；不能根据当前会话反推缺失的来源证明，也不能把缺证选区当作 full。派生记录只表达来源关系，既有 Resident 的身份、当前会话、trace、消息和 Workspace 各自保有独立事实。正常创建和启动不扫描或改写历史派生记录。未完成创建始终遵守原 owner 冻结的创建意图，不因派生信息缺失而删除或解除未完成状态。任意挑选消息的 visible 模式不属于当前 Fork 协议；引用回复仍是普通消息功能。

### 首次输入与失败恢复

完整、最近轮次和消息截止点 Fork 均按数据库顺序交付冻结的 Segment。原生会话按当前绑定只追加有证据表明尚未送达的后缀，无状态 Model API 每次读取本轮输入之前的完整窗口。目标协议无法保留角色、图片、工具调用或结果时，投递返回明确错误。

账号切换只提交配置并解除旧活动绑定，不额外执行模型总结。首条真实输入同样由 Fork 的种子投递完整有效窗口；当前 Resident 的身份、能力配置、工作区及 trace 保持连续。旧绑定上的初始化完成状态不能跳过新绑定所需的上下文导入。

以当前目标 Provider 会话中本 Agent 的真实输入接收事实判断是否已交付。创建空会话不等于历史已接收；接收前失败重试仍使用相同窗口，接收后不再重复附加。明确 ClearContext 后不会恢复被清空的内容。

创建过程复用固定 Resident ID、冻结引用及 forked 回执；重试不覆盖子 trace 的新内容。初次输入失败保留真实失败记录，不因切换或 Fork 自动重投。

### 初始化状态与原队列恢复

Fork 创建及 compacted 的首轮前压缩共用原初始化与恢复机制。普通 full/recent/message 分支不新增模型摘要任务；compacted 明确执行目标压缩，完成后再处理排队业务。

`GetResidentInitialization(resident_id)` 读取初始化状态；`RetryResidentInitialization(resident_id)` 只恢复初始化，不建立新 Resident，不重发业务消息，不改变用户选定的上下文策略。读取要求目标 Resident 的 @viewer，恢复要求 @contributor。初始化尚未完成时，普通输入仍以原身份排队，不能覆盖创建工作；失败收尾与执行确认也不能因为已有 Session 而丢弃初始化工作。阻塞初始化期间的 Mailbox 读取包含已经接纳的原 pending 输入，保留作者、正文、媒体与顺序。

Fork 初始化的付费确认由初始化自身持有。人类在正式 `RetryResidentInitialization` 中同时提交刚读取的 `expected_initialization_id`、`credits_consent={account_id,confirmed:true}` 和本次幂等键；账号必须与该初始化的稳定目标账号相同，主体、管理权限及新鲜 credits 读数沿用同一准入规则。已完成的初始化和已变化的尝试不能复用旧确认；没有确认时不增加额度例外。

运行设置在当前初始化未完成时显示“继续初始化”，隐藏新会话上下文策略；该操作恢复当前尝试及已排队消息，不发起 Session 替换。人类在同一页面明确勾选本次目标账号的 credits 确认，页面提交当前初始化 ID。关闭后重新打开、目标尝试变化或刷新状态均清空勾选，后续会话不继承；非人类主体不显示付费确认。

确认恢复原创建工作及冻结历史，不调用普通会话迁移，不重发排队消息。创建和首轮前压缩分别只授权当前步骤的唯一 Execution；恢复候选的授权只属于该候选。初始化完成后，授权提升到实际目标 Provider Session 引用，原队列按既有接单状态继续。中断恢复复用同一授权及执行身份，已提交结果只重试授权同步；明确失败后换用新候选时须重新确认，后续 ClearContext、重新开始、换账号和新 Fork 不继承。

恢复前核对当前绑定、冻结子 trace 的 forked 回执和原执行事实。原执行仍活动、绑定已变化、冻结引用不完整或不匹配时拒绝开始重叠尝试。已有可证明完成的原压缩直接收敛；Worker 失租或 failed 状态本身不证明原生压缩副作用已结束。原结果不确定时，恢复在独立候选 Agent／Session 中导入原冻结引用并压缩，不继续修改旧 Session。只有候选压缩执行已完成且规范 Segment 与候选绑定一致，才在 AgentData 同一事务内比较原绑定、采纳压缩事实并提升新绑定，写入不可变提升凭据。失败或比较冲突保留旧绑定、原队列及审计事实。

候选创建、压缩与提升使用固定身份；丢回执后读取既有事实，不重复已接纳的原生操作。相同请求键重放原受理回执，当前状态另由 Get 读取；不同请求键在进行中的 attempt 上也复用同一初始化身份。明确失败或取消后才允许显式重试新候选。恢复不会改写旧失败为成功，也不证明旧原生进程已经退出。

初始化成功后仍遵守当前接收闸门。关闭接收时可以显式推进初始化，但业务保持排队；开放后按既有队列推进原消息。受理回执中的 pending／running 不表示完成，须读取 completed 后再确认业务已开始。这个流程不使用普通 RestartSession，也不回退为完整或空白上下文。

## 实现说明

### 创建与交付流程

`ForkResident → 权限/来源/目录校验 → 按 full/recent/message 选择并冻结来源 Segment → 创建子身份与 trace → 原创建/压缩初始化 → 等待真实输入`。

`第一条实际输入 → 检查初始化与当前绑定接收事实 → 从 canonical trace 构造 Fork 种子 → 注入目标规则与身份 → 正常发送 → 持久接收确认`。

`RestartSession → 等待当前工作 → 校验完整有效窗口、目标配置与旧绑定 → 条件保存配置并解除旧绑定 → 第一条实际输入复用同一 Fork 种子路径`。配置保存失败恢复旧绑定；操作不会自动重投失败业务。

AgentData 统一选择压缩、清空及用户显式范围限定的窗口。Fork 固定引用并建立子 trace，Execution 按当前会话的送达凭据计算增量，Provider 负责编码。配置及读取保留原有 trace。

已持久提交的 compact/visible 交接材料继续由历史消费者恢复；native/local 短交接记录在尚未接收输入时使用其 canonical trace 的完整有效窗口。已受理但尚未完成的旧切换仅允许原提交者以精确原请求续接，并归入 preserve；不接受新的 native/local 迁移。

### 状态归属

SocietyService 拥有 Resident 身份、当前归属、派生来源、Workspace 绑定及执行配置。AgentData 拥有不可变内容、trace、会话边界和运行证据；Chat service 从 trace 投影页面对话。ExecutionService 创建、绑定并驱动 Provider 会话。


### 当前执行设置的唯一 owner

注册完成的 Resident、配置弹窗、Fork 继承、Conversation 快照和执行请求统一通过 `read_resident_execution_settings` 读取当前数据库配置。更新由 `write_resident_execution_settings` 校验并写入同一 owner，Conversation 只发布带时间的设置变化回执，不维护可独立修改的当前设置 JSON。

`execution_settings` 保存模型、推理强度、服务等级、协作模式、权限预设、初始指令和子 Agent 等模型调用策略；`harness_config` 保存 mode 与已注册 feature 的有限结构参数。API 的 `runtime_settings` 由两者组合生成读投影，未知字段、未知功能或非法参数一律拒绝。Harness 参数不能隐含覆盖 Resident 的当前模型或账号。

未登记的创建候选可以暂存这两部分，准备完成后随 Resident 提交；执行请求、重启候选和历史变化事件可以保存明确归属于该次操作的快照。快照不成为另一份可写当前设置。账号选择与目录同步使用已经过权限判断的候选设置，不在缺少 actor 时重新推导权限或改变已准备的配置。


### Fork 与并发成员删除

Fork 的上下文和 Provider 准备不持有 Lineage 数据库行锁。准备前的图校验与准备后的节点、继承边提交各使用一个短事务，读取并锁定当前 Lineage 定义。提交以当时仍有效的成员集合为基础；期间删除无关成员不阻挡 Fork，也不会把已删除成员重新加入图。若来源成员在准备期间被删除，提交返回冲突，并清理尚未完成的子 Resident。

## 创建分支的完成边界

Fork 成功响应必须在新 Resident 与继承边提交、Resource 身份和创建者凭证发布确认后返回。

只返回身份与创建状态的 `ForkResident` ISA 回执不装配随后会被丢弃的完整 Lineage 展示投影；内部调用显式使用 `include_lineage=False`，仍核对新 Resident 与继承边存在，并先等待 Resource 注册确认。直接图调用默认返回完整、经授权核验的展示视图。两种返回方式共享原有来源权限、版本重核、创建与 Family 归属、初始化、失败补偿及幂等恢复语义，不以无关节点的运行状态装配作为身份回执返回条件。
前端随后在当前页面选中新节点并直接打开它的 Chat，无需重新打开。发布暂时失败时保留已提交的分支，通过同一指令及幂等键补做投影；不得重复创建分支，确认期间不持有图或 Resident 状态锁。

格式标签不作为准入门禁；读取校验实际字段、身份、引用与完整性，指纹继续绑定原始材料，规则见 decision_86aed2f0e8c7。

旧 Fork 模式通过 resident_fork_migration 正式维护入口一次转换，完整安装 seed 已保存规范模式和独立 recent_rounds。未完成创建通过明确选择 operation_id 的 creation_intents owner 转换，保留身份与冻结材料；迁移不自动启动或取消创建，未知状态原样拒绝。
