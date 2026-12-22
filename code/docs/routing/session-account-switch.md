# Resident Session 重启、账号切换与上下文清空

Resident 是 Portal 中有稳定身份的 AI 节点。它长期保留 ID、所属 Lineage、Resident Folder 和工作区，同时通过某个模型服务商（Provider，例如 Codex、Claude Code、Kimi Code）的会话继续对话。会话会变长、账号会用完额度、有时需要换一个 Provider，这时用户需要在不改变 Resident 身份的前提下更换它的模型会话。

能力配置、会话装配与账号切换的统一规范入口为 [Resident 能力配置](resident-capability-config.md)。本篇规定会话生命周期，按用户目的区分三项操作：

- **切换账号**：复用原 Fork 的完整有效上下文继承，保留当前 Resident 身份、历史和工具过程。当前工作结束后提交配置，首条真实输入沿同一 Fork 种子路径交付；配置保存失败恢复原绑定。
- **重新建立会话**：通过 `RestartSession(resident_id=…)` 显式重新建立会话并保留完整有效上下文；界面不提供同账号重开入口，普通参数修改使用设置接口，清空另用 ClearContext。
- **清空上下文（Reset Context）**：归档当前对话和运行资料，释放当前会话；下次真实输入才建立空白会话。

这些操作都保留 Resident 的身份、所属 Lineage、Resident Folder、工作区绑定和文件。公开接口复用 `RestartSession`、`GetSessionRestart`、`CancelSessionRestart`（decision_d19b9909a674）以及 `ClearContext`、`CreateContextReset`（decision_2fe6fd5367fb）。

## 基本概念

| 名称 | 含义 |
| --- | --- |
| 模型会话 | Provider 为一段连续对话保存的状态。重启和清空改变的是它，不是 Resident。 |
| 会话绑定（Provider binding） | ExecutionService 的会话管理器（SessionManager，[SessionManager 与 Provider Binding](../providers/session-binding.md)）保存的一条记录，说明 Resident 当前使用哪个 Provider、哪个账号路线和哪个会话，以及配置指纹、系统指令已附加的次数和 Agent Harness 工具状态。这些字段只能整体替换。 |
| 对话 | Portal 保存并在页面显示的用户消息和 Agent 回复。 |
| 运行资料 | 当前任务、最近的错误、本轮用量、模型上下文窗口状态和会话的创建方式。当前控制事实由 Resident 与执行服务保存，已经结束的轮次和执行收据保存在持久运行记录中。 |
| 接单开关 | Resident 是否开始执行新到的消息。关闭时消息仍被接收并排队，只是不开始执行（decision_2a3ff353165c）。 |
| 重启记录 | 一次重启的进度，保存在 Resident 记录的 `session_restart` 中，包括 `restart_id`、来源与目标、所选策略、状态和阶段。 |

## 重启会话

首次配置允许没有来源账号，无需为缺失的来源请求默认账号。仍需检查操作者权限及目标使用权。等待配置的准备工作保留原输入身份，切勿重发原请求。

### 用户在哪里操作

Resident Menu、Chat 运行摘要和 Family 成员共用运行设置面板。只改当前 Provider/账号的模型、effort 等参数走 UpdateResidentSettings，沿用原会话。切换账号用 `RestartSession` 提交目标账号配置，复用完整 Fork 的上下文机制；单一保留方式不额外显示选择框。默认等待在途工作，跨 Provider 须明确目标模型。选择账号不执行动作，点击“切换账号”才提交；关闭面板不取消已受理操作。Fork 自身继续提供完整上下文、压缩继承、最近 5/10 轮、消息截止点与目标 Provider/账号选择。

相同 Provider、相同稳定账号 ID 的 switch_account 无参数变化时是 noop；带模型或 effort 等变更时明确拒绝并指向 UpdateResidentSettings，防止误建交接。原生参数修改继续同一会话：Codex/Kimi/OpenCode 随下一请求更新，Antigravity 调用同会话 set_model；Claude/DSH 可能重开底层进程并 resume 原 session，不创建 Portal 记忆副本。Kimi/Antigravity 不提供独立 effort；不支持的值由目录和适配器校验拒绝。DSH 参数应用异常会记录警告，不能把设置保存等同于后端已生效。

运行设置按“AI 后端 → 账号策略 → 固定账号（仅固定模式）”组织。自动模式隐藏固定账号控件，策略只在当前后端支持时显示。切换后端立即换成该后端模型目录，不等待选定具体账号；读取期间隐藏旧参数，失败时禁止保存并保留可用的账号策略/手选入口。Model API 必须先选已登记账号，再读取模型目录。目录响应以本次选择版本为准，迟到响应不能覆盖新选择；同一后端改选其他固定账号也按目标账号 ID 重新读取目录，返回当前账号恢复原参数草稿。

按额度自动时，页面合并目标后端下该 Resident 有权使用、已启用且可接单的订阅账号模型，排除已登出和登录过期的账号。提交时只指定后端、模型和参数。服务端重新检查权限、额度、模型及推理强度，按[统一账号选择](../accounts/execution-accounts.md#统一账号选择)优先选择有空位且剩余百分比最高的兼容订阅，核验交接方案后冻结目标配置。预览账号不能作为本次 credits 授权目标。account_selection 随 RestartSession 请求、幂等意图和目标设置保留。同后端仅改策略走 UpdateResidentSettings，从下一轮生效，不创建迁移或重投原输入。

### 弹窗刷新与提交校验

运行设置和 Session 操作由共享的 Resident 运行控制器管理。弹窗打开后，普通运行通知、Resident 数据刷新和快照补读保留用户已选的目标及提交能力；缓存版本只用于丢弃过时的读取结果。

提交前重新读取该 Resident 的权威投影，核对当前 Backend、执行账号、会话绑定的 Provider 与账号，以及当前操作权限。实际路线变化或权限不足时拒绝提交；读取失败时不发送修改请求。浏览器登录身份的变化单独使已打开的弹窗失效，异步校验前后都检查身份与弹窗是否仍然有效。进行中的迁移仍阻止冲突提交，同一弹窗的重复点击合并为一次请求；服务端继续负责最终授权、生命周期冲突检查与迁移幂等。

### 设计点

- **发起和取消会话重启需要对该 Resident 的 `@contributor` 权限。** 读取重启进度需要 `@viewer`；两者都由当前权限方案判定（decision_b820faf42218）。
- **配置提交与会话准备分别报告。** 新迁移只接受 preserve。校验 canonical 有效上下文，保存目标配置并解除旧活动绑定，返回 configuration_only=true、context_result=pending_first_input、model_operation=false。旧会话和完整 trace 保留，首条真实输入复用完整 Fork 的种子投递。配置保存失败恢复旧绑定。旧绑定上的初始化完成标记不阻止新绑定导入上下文。
- **候选保留完整平台配置。** 切换或重启使用当前设置 owner 的完整能力与 Prompt 配置，包括 Tools、MCP、Skills、Portal 注入策略和业务指令；按目标 Provider 验证并记录实际装配结果。只复制一个工具名称不能证明配置已保留。`hatg_instruction` 的参数定义与执行处理来自正式 ISA，Markdown 可以强调其使用方式。
- **普通输入沿用当前会话。** 工具名称记录缺失、为空或不包含 `hatg_instruction`，均不得自动关闭接单、创建替代 Session 或执行精简交接。会话工具元数据不构成自动重建的触发条件；显式 `RestartSession` 的调用、已受理迁移的恢复与原会话故障恢复各自遵守原有契约。历史自动工具刷新记录保留用于审计，不据此发起新的重建。
- **重启期间 Resident 暂停开始新工作。** 发起重启时，Portal 关闭这个 Resident 的接单开关；新消息照常排队，等新会话切换完成或旧会话恢复后才执行。完成后，Portal 只重新打开由本次重启关闭、且之后没有被人工改动过的接单开关。
- **跨 Provider 显式选择模型。** 目标 Provider 与账号来自已鉴权目录；未指定账号策略时，同 Provider 沿用当前账号；显式 account_selection=auto 时不传 account_id，由 Execution 的统一账号选择按目标模型、推理强度和可用额度解析目标账号；API 账号不支持该模式。固定账号模式显式选择账号。跨 Provider 仍须提交在目标目录中显示并选定的模型，不静默继承来源模型。完整保存平台能力与 Prompt 配置，逐项校验目标 Model、Effort、Mode、Speed、Permissions 及 Provider 专属参数；不兼容时明确拒绝，不静默丢字段。准备时冻结目标配置，成功提交后才替换当前 Provider、账号和配置。
- **首条真实输入**按持久 intake 与权限进入执行，Scheduler 核对容量、绑定与间隔。配置保存本身不授予 credits。
- **已有一次重启没有完成时，相同参数返回已有记录，不同参数先取消旧重启。** 通过 `RestartSession` 发起的新请求等待旧重启的生命周期清理完成后再开始；清理超过本次调用的等待期限时返回冲突，调用者稍后重试。
- **Codex 原生目标在重启后暂停。** Resident 有进行中的 Codex 原生目标（`/goal`）时，切换完成后该目标变为暂停，原因记为 `session_restart`，避免新会话在没有确认的情况下自动继续旧目标。

### 上下文方案

| 操作 | 可用记忆方式 | 交付时机 |
| --- | --- | --- |
| 账号/Provider 迁移，包括真实用量失败后授权的切换 | preserve，复用完整 Fork | 首条真实输入 |
| Fork 新 Resident | full、compacted、recent、message；默认 full，recent 要求 recent_rounds | 原创建/压缩初始化与首次输入流程 |
| 同账号修改模型/effort | 不创建记忆交接 | 原生会话下一轮按新参数执行 |

preserve 继承 canonical trace 的完整有效窗口，遵守已有压缩与清空边界，保留工具调用和结果。上下文校验、Segment 引用及首次输入种子复用原 Fork，不另建有界摘要实现。新迁移拒绝 native、local、smart、compact、visible、fresh；清空和压缩继续使用各自入口。Fork 的选择与交付合同见 [Resident Fork 的上下文继承与 Provider 选择](../providers/resident-fork.md)。

Codex 在新会话先投递冻结的有效窗口（最近压缩点及其后的片段）。首次导入保留原工具输入、输出和顺序。提交执行时优先记录显式模型和推理强度，未显式指定的字段取本轮 runtime_settings。目标原生会话报告导入超限后，按实际上下文窗口分批压缩。恢复无需查询来源，模型相同或名称缺失时走相同流程。仅在确认被拒绝的输入尚未产生模型工作、工具调用或额外插话后才允许重试。恢复按目标窗口扣除当前输入并留出余量。如果估算已超预算，保留不超过剩余预算一半的最近完整尾段。在独立线程中按顺序分批压缩前缀，每批新材料的目标为窗口的一半，最多 192 Ki tokens，整组并行工具调用和结果保持在一起。压缩输入中重复的长编辑共用部分用摘要标记，原始 trace 不变。各批沿用上批压缩后的上下文，全部完成后才在原 trace 中插入最终检查点，用检查点与原尾段重试。单独一个检查点仍放不下时返回诊断。

Fork 和账号切换都注入目标自己的 Portal 核心规则、身份及既有配置。切换不重投失败或结果不明的旧输入，不重新执行历史工具。已提交的旧初始化和 compact/visible 材料继续按既有恢复协议处理；尚未送达的 native/local 记录使用完整 canonical 窗口。

### 自动切换的模型与推理强度

Family Menu 和 Lineage Menu 的成员运行设置可以分别设置「自动账号切换」「额度暂停时换号」和「允许跨模型／账号种类」。选好要修改的策略后，默认应用到范围内的全部可编辑成员。勾选成员后，按钮改为应用到所选成员。Family 范围包含成员、Router、Steward 及子 Family 的实际运行成员。Lineage 范围包含整条 Lineage 的运行 Resident。门面没有执行会话，配置直接写入各 Resident。批量保存对每位 Resident 校验权限和设置版本。全部符合时直接说明无需更新，其余结果按实际情况显示更新、原设置已符合及未确认更新的数量。运行页沿用 Menu 的统一尺寸，表格在窄窗口内横向滚动。其余额度阈值与备用顺序沿用各 Resident 的设置。批量保存只改策略，账号恢复仍按各自的触发条件处理。

账号资格和计费边界由既有自动切换策略决定，模型兼容规则不增加新账号种类的使用权限。真实失败恢复使用 Execution 的目录兼容规则，并把选定 model、reasoning_effort 显式写入同一个持久 RestartSession 意图，不依赖目标初始化的隐式默认值。

Effort 首先保留原字面值；不支持时，按 none、minimal、low、medium、high、xhigh/max、ultra 的顺序选择不超过原强度的最高可用档（xhigh 与 max 为同档）。原值未知、未显式设置或没有可兼容档时，使用目标模型声明的默认 effort；未声明默认时传空值，由目标适配器采用其正常默认值。目标模型不提供 effort 时清空。兼容规则不绕过目标目录最终校验；目录失效、无有效默认模型或准备时能力变化导致校验失败，迁移失败并保留原任务，不偷偷改成另一个目标或重投输入。

候选排序使用账号观察中的新鲜目录。用户点击自动迁移时，若订阅账号的目录还未就绪，按候选顺序向运行时目录核实当前模型，跳过无法确认的账号，找到合适目标即停止。后台轮询不追加查询。持久迁移意图生成时，若该目录不新鲜则向现有 Provider 目录 owner 读取。最后由 RestartSession 在目标会话准备时再次验证，并沿原有配置版本栅栏提升绑定。模板是创建时配置来源，不会由迁移写回；已经漂移的 Resident 不通过后台批量覆盖模板来修正，应先核验其当前配置和迁移记录。

### 自动目标选择

先在当前类别中保留当前模型，过滤不满足额度、权限、计费、可用性或模型支持条件的账号，再按用户明确配置的账号顺序选择。未指定顺序的合格订阅按剩余百分比降序排列，余量相同时优先低负载。跨模型开启且同类同模型无合格目标时，按显式的「账号类别 · 指定模型」列表逐组查找。目标模型必须与该项一致；无匹配时保留原绑定并提供人工入口。执行前复核目标条件及设置版本。切换复用持久迁移、上下文交接与原输入恢复协议。

### 自动额度交接

执行者开启实际失败切换后，手动迁移与失败输入恢复共用 preserve 配置合同及原 Fork 上下文投递。来源无需生成摘要，目标不接收额外整理轮次。绑定与设置版本继续条件提交，账号、模型和 effort 按既有兼容规则选择。

启用自动账号切换后，已因额度关闭接单且有排队请求的 Resident 会按当前策略选择候选账号。只剩正在运行的任务时，可另用「因额度不足暂停接单时自动换号」提前准备。个人设置和 Family／Lineage 批量保存都使用成员自己的策略。

当前仍处于额度关闭状态的 Resident 找到合格候选后，平台可把仍有可恢复检查点的额度失败输入按原身份放回暂停的队列。已关闭自动恢复、已耗尽恢复次数、已完成、已取消以及其他失败原因不参与。切换成功并开放接单后，原队列在目标绑定继续执行。原 trace 和操作身份持久保留，以目标绑定中的真实输入接收事实判断 delivered。手动切换和非额度迁移不因此重派旧失败。

### 正在运行的工作

- **普通切换默认等待当前工作完成。** Portal 持久保存 preserve 请求，在同一事务关闭接单并记录 status=accepted、phase=waiting_current_execution；当前工作继续，新输入排队。当前轮结束后校验最新完整有效窗口，服务恢复沿原操作继续。
- **停止只针对选定的输入。** 如需主动停止当前工作，先对目标输入调用 `CancelInput`，核实该轮执行已经结束，再调用 `RestartSession`。后续队列保留。 停止受理后可用 `GetInputState` 或对话事件确认执行终态；旧输入结果不明时无需重做业务，已失败输入由独立恢复入口处理。
- **只是在排队、还没有进入执行的消息不妨碍重启。** 消息、任务和队列位置保留。迁移记录接单开关的变更编号；成功、失败或取消时，只在编号仍一致且确由本次迁移关闭时重新打开。原先人工关闭的开关保持关闭，期间发生的新开关操作优先。

- **账号停用、登录失效或额度达到接单限制时，Chat 提供恢复入口。** Family 门面显示实际承接成员的账号状态。有迁移权限的人可以手选目标，或使用 `RestartSession(auto_recover_account=true)` 按该 Resident 的账号和模型优先顺序、使用权限、额度要求选定目标。自动选择保留日常选号策略。找不到合格账号时保留原请求和账号，可继续手选。两种入口都按普通会话迁移保留上下文与排队输入。
- 延迟迁移发现旧执行已被领取时，通过原执行 ID 重新接续结果收尾。已提交执行沿用原绑定，写入原输入的结果后再推进迁移。
- **已提交但尚未被 Worker 领取的额度等待请求可原子交接。** Society 持久记录原输入、迁移操作与原/替换 Execution 身份，再由 ExecutionService 在 Scheduler 行锁内确认仍为 queued、没有领取者、尝试、checkpoint 或 Stop。确认后只撤回内部 Execution，并在同一事务保存可回读的交接凭据；业务输入不记为取消，也不生成某人主动停止的通知。已经领取或事实不明时不强行交接。会话迁移完成后，以原消息和队列位置在新绑定上重新准备执行，不复用旧路由的 prepared prompt；迁移失败或取消则在原绑定恢复准备。公开 restart_id/request_id 保持不变，内部 execute 幂等键独立；丢失回执按固定交接身份核对，不能重复执行或凭超时推断成功。 如果原输入在撤回确认前已经进入终态，直接沿该输入的终态结束交接，保留迁移结果和其余队列。后续迁移或上下文清空受理时也可清理同一份已终止的交接记录。如果交接仍在等待，而原输入已结束、下一条输入已进入执行队列，则重新核对下一条输入的领取状态，并为它选择新的交接身份。取消操作只作用于等待中的迁移，已完成的迁移回执保持原结果。
- **仅保存配置、没有会话且只有一条尚未被执行层认领的 Codex 执行时，可直接改它的账号。** 这种情况下选择“等待完成”并换到同一 Provider 的另一个账号，Portal 把这条排队执行的账号路线改为目标账号，并保存为 Resident 的默认账号；执行、任务、消息和输入的 ID 都不变，也不创建会话。执行已被认领或已有会话时，不使用这条路径。旧版本已受理的候选 Session 请求不使用直接改派；已提交未领取的原输入按上述原子交接协议保留，再准备并条件提升目标 Session，不能先改派旧执行再让它与新会话创建竞争。 这项操作先核对当前调用者的 Resident 管理权限，再用原输入已核验的发起身份定位排队执行；实际切换账号的人单独记入操作审计。两种身份可以不同，切换不改变原输入的归属。缺少原输入身份时拒绝改派，不借用当前操作人或 Resident owner 的身份。
- **旧会话和新会话不会同时接收用户输入。**

### 无会话、注册与配置保存

会话的账号归属与 [执行账号的统一账号选择](../accounts/execution-accounts.md#统一账号选择) 一致。有绑定时，即使服务路线为空，沿用该绑定。延后清空上下文及恢复初始化时也保留这个选择。尚无绑定时，只有允许隐式选择且未指定路线的配置才采取默认选择。

当前账号支持所选模型时，页面按当前账号的模型目录保存参数，即使该账号没有列在迁移候选中也可以保存。自动模式下，选择仅其他订阅账号支持的模型后，用户需明确点击「切换账号」才交接会话。选择另一个固定账号或从自动选号改为固定账号时，才需要选定目标账号。

注册身份、保存运行参数或能力配置、建立空会话都不产生“请整理并确认初始化”的隐藏模型任务。还没有原生会话且没有本次credits确认时，切换通过配置事务保存目标账号和完整配置；保留已暂存且仍有效的来源上下文，由首条真实输入完成懒建与交付。结果可返回 `completed`、`configuration_only=true`，明确尚未创建 Session。提交前检查绑定与设置版本，已经变化则拒绝过期候选。

无原生会话不等于没有上下文：待交付来源材料和有效历史按原 Fork 的 canonical 有效窗口保留；不把未知读成空白。配置提交不改变原 Segment 或 trace；清空只通过独立 ClearContext。

### 与 Model API 的边界

Model API 继续使用统一设置与已登记路线 ID，配置目录展示其协议参数、超时、重试、历史开关与预算；Jev 保留自身问题表单。目标模型必须显式校验，目录不可用时拒绝提交。

原生 Provider 与 Model API 间迁移同样使用 preserve 和原 Fork 的上下文种子；目标模型和协议参数按登记账号校验，参数不兼容明确拒绝。原 trace 与旧会话审计历史保留；上下文继承不承诺复制厂商私有 KV 状态。所有迁移复用等待、幂等、取消和条件提交。

### 进度与取消

迁移进度入口与修改入口分开控制。已有迁移处于 accepted、submitting、confirming 或 cancelling 时，仍可打开原迁移的进度面板、刷新状态及按权限取消；这些状态仅阻止冲突提交和运行设置修改，不阻止读取进度。打开与提交仍分别核验当前身份和权限。

延迟迁移按 Resident 独立推进。一个 Resident 的交接回执暂时不可确认或发生身份冲突时，保留其持久意图供后续核对并记录对应 Resident 的错误，不中断其他迁移或后续执行恢复扫描。独立上下文（例如定时触发）的 Resident turn 可以是无会话绑定的 stateless 执行。交接这类未启动输入时，须由不可变 Execution 请求同时确认 agent_id、metadata.resident_id、business_type=resident 及原输入 client_user_message_id，且逻辑 binding_id 必须属于同一 Resident；缺原输入归属、其他业务和跨 Resident 均不得交接。普通 stateless 调用仍返回未撤回并保留原执行，持久会话的绑定不匹配仍拒绝。两类合法交接都必须在同一行锁下确认尚未领取、尝试次数为零、无 checkpoint、无 Stop，保留原输入与随附 info、唯一替代 Execution 及幂等回执；迁移失败/取消则按原交接合同在保留账号上恢复准备。任何错误都不能被解释成已撤回或迁移成功。

- **按实际完成阶段报告。** 配置完成返回 completed、configuration_only=true 和 pending_first_input，界面说明首条消息才交接；不表示模型已接收。刷新、断线或 HTTP 504 不撤销操作，也不证明失败。
- **交接消费状态由当前事实投影。** 配置回执及冻结材料保持不变，读取接口用 configuration_context_result 保留原结果；同一操作、目标绑定和重置边界有效，且目标会话已接纳输入上下文时，当前 context_result/handoff_state 为 delivered，表示材料已送达，不证明模型总结成功。明确清空上下文后为 discarded；未接纳仍为 pending_first_input/pending；事实缺失、目标或操作不符时为 pending_first_input/unknown，不以空 Session 存在推断已交接。
- **进度反映实际动作。** 等待、冻结材料、提交配置及首条输入交付分别可观察；新迁移没有模型整理阶段。终态为 completed、failed 或 cancelled，取消期间为 cancelling。
- **查询按 Resident，取消指向确切操作。** `GetSessionRestart` 只接收 `resident_id`，返回最近一次操作的 `restart_id`。取消等待时，`CancelSessionRestart` 接收 `resident_id` 和 `restart_id`。取消保留原会话，不停止原工作，按本次接单开关编号释放等待。已提升并接受目标输入后，不能用取消回滚历史；返回旧账号需要新的操作。关闭面板不等于取消。

## 清空上下文

### 设计点

- **清空上下文需要对该 Resident 的 `@admin` 权限。** 没有权限的调用按权限系统返回拒绝。
- **清空入口按是否等待区分。** 立即清空用 `ClearContext`。若要等待当前轮结束再清空，用 `CreateContextReset`。等待期间挡住下一条输入提交，原账号和队列保留。
- **清空边界和清理步骤一起提交。** 达到边界后，一次数据库事务保存清空时间、保留队列和原账号、移除旧的用量与上下文派生状态，并登记归档和释放。默认立即清空返回清理操作 ID；`CreateContextReset` 返回稳定的等待回执 ID，查询通过 `GetSessionRestart(resident_id)`。等待期间可以凭该回执调用 `CancelSessionRestart`，取消清空仍需 ClearContext 的管理权限。
- **归档只包括清空开始时已有的内容。** 后台依次把当时已有的对话消息标为已归档，释放原来的会话绑定。这些步骤由持久的生命周期队列执行，服务重启后继续，直到完成。
- **清空动作保存为有位置的运行记录。** `context_archive` 保存 `context_reset` 操作身份、清空时间、执行者及归档消息边界，位置固定在清空时记录的边界；它不形成 Segment、不加入内容 trace，也不保存旧正文副本（decision_b1ab45c4b3ec）。清空后到达的新内容位于此边界之后，迟到的归档投影不能掩盖新消息。同一次操作幂等复用同一身份；`context_reset_at` 是最近一次状态观察，历次操作及顺序由运行记录承载。旧清空 Segment 在结构整理中转为运行记录并保留原位置。
- **清空期间新到的消息排队等待。** 归档完成后按顺序执行，由新的空白会话处理。
- **清空之前的会话不再算作上下文。** 清空时 Resident 记录 `context_reset_at`（毫秒精度）；在此之前运行过的 Provider 会话都属于被清空的上下文。所以清空后、发新消息之前重启，只保存配置（见“还没有会话时只保存配置”），既不跑交接，也不带上一会话的压缩摘要；这时 Fork 这个 Resident 得到空白上下文。清空之后开始的会话（包括绑定前就失败的一轮）照常处理。
- **尚未交付的 Fork 来源材料一并清空。** 还没开始第一轮的 Fork 被清空时，它从来源得到的上下文同属被清空的内容，第一轮不再收到来源上下文，与“全新上下文”重启相同。
- **会话还在运行一轮时，释放等这一轮结束。** Claude 守护进程按 session key 复用存活的会话；它还在运行一轮时（例如工作进程交接后留下的一轮），释放报告失败，生命周期队列 5 秒后重试，以免下一轮接着旧会话。DSH 在这种情况下同样报错重试。
- **长期说明和文件保持不变。** Resident Folder 中的 `resident.md` 等长期说明、工作区绑定和工作区中的任何文件都不受影响。

### 页面行为

- 用户在 Chat Workspace 中确认“清空上下文”后，页面立即清除当前可见消息，并暂时禁用发送和停止按钮。
- 页面忽略清空开始之前到达的旧状态快照，避免已归档的消息重新出现在空白界面上。
- 成功后，页面让相关缓存失效并重新读取空白状态；失败时重新读取对话和会话状态，回到操作前的样子。

## 实现说明

### 重启的执行过程

1. 校验当前操作者、操作意图、preserve 策略、目标目录及完整配置；同账号只改参数走设置接口。
2. 默认等待在途工作，持久保存原操作并管理接单；排队输入保留原身份和次序。
3. 核对源绑定、设置版本及有效边界，通过原 Fork 的校验确认完整 canonical 上下文可用。
4. 以源绑定和设置版本条件提交目标配置与操作状态，保留完整 trace；保存失败恢复原绑定，不覆盖并发新状态。
5. 返回配置完成。首条真实输入懒建目标会话、注入核心规则和材料；接纳后才报告 delivered，不另发初始化模型轮次。

原操作 ID、请求键、真实操作者及来源版本随记录保存。响应丢失先查询同一操作；不盲目重投原消息。设置保存仍使用 settings_revision/expected_revision；后台恢复和取消沿既有状态 owner，不另设状态库。

### 清空的执行过程

`resident_intake_domain` 中的清空入口在 Resident 状态锁内完成检查，在同一个事务里保存重置后的 Resident 记录、清除当前任务，并向生命周期队列登记三个步骤：`context_archive`（保存带位置的清空运行记录，再按开始时的消息边界归档对话）、`archive`（用一次目录改名把运行资料移入归档目录，目标已存在时报错、不覆盖）和 `release`（释放原会话绑定）。归档不改变 Resident 身份，也不移动 Resident Folder 或工作区。

### 状态归属

- SocietyService 保存 Resident 身份、owner 权限、接单开关、有限重启记录和生命周期队列；当前执行配置保存在 `society.residents` 的 `execution_settings_json`、`harness_config_json` 和 `reporting_json` 中，不由 `runtime/settings.json`、Resident 顶层模型字段或 Conversation 的设置副本决定。
- SessionManager 负责会话绑定的创建、验证、替换和释放。释放操作使用生命周期记录捕获的精确绑定、Provider 和账号路由，不启动模型轮次，执行请求的 cwd 为空。Workspace 已删除或默认绑定已解除时仍可释放；当前绑定已被替换则拒绝释放新会话。释放沿用持久操作与 Execution 身份恢复，只有确认成功后才删除对应绑定。工作目录存在性继续由创建会话和执行输入的入口校验。
- AgentData 保存不可变内容、当前 trace 和清空等运行操作；Chat service 负责页面消息的展示与归档窗口，不把清空动作变成模型内容。
- Resident Folder 与工作区的结构分别见 decision_ccb99a00eebd 和 decision_8838269736d3。

### 设置读取与候选提交边界

模型、推理强度、服务等级、权限/沙箱/审批、业务指令、Prompt 注入策略、子 Agent、协作模式及 capability_config 属于 execution_settings；Harness 结构单独保存在 harness_config。数据库当前设置 owner 统一负责这两部分，runtime_settings 只是读投影，字段边界与 expected_revision 见 decision_8b2fa224616b。

候选 target_runtime_settings 冻结当前完整平台配置及显式目标改动。capability_config v1 的 Tools、MCP、Skills 和 Prompt 配置不能因换 Provider 被默认值覆盖；不兼容字段明确报告。该快照属于一个 restart_id，不成为第二份可写当前配置。

_apply_resident_session_target 仅准备候选。提升和配置提交须同时验证原 binding 与设置 revision；保存失败按恢复合同处理，绝不覆盖并发更新后的绑定。只有配置的路径也使用同样的条件提交规则，保持 Provider、账号与配置一致。

清空保留执行配置、Harness 和真实来源证明；历史 native_fork/historical_adoption 只表示过去来源，不强制恢复旧 Session。新迁移不清空 trace；独立 ClearContext 才改变有效上下文边界。

### 实现来源与入口定位

会话重启与清空上下文的实际实现分别位于 `management_portal/society_service/resident/restart_domain.py` 和 `management_portal/society_service/resident/intake_domain.py`，公开 Resident 操作经 `management_portal/society_service/resident/domain.py` 聚合。`management_portal/society_service/lineage/domain.py` 是 Lineage 聚合装配入口，不另行实现重启或清空；保留该入口说明，不把它列作本规则的具体实现文件。

原语静态定义 `lineage_primitive_definitions.json` 提供通用图编辑和事件字段，不包含 `RestartSession` 或 `ClearContext` 操作实现；重启与清空通过上述实际领域函数和 Session 操作面板进入。此文件作为编辑器背景定位保留，不列作本规则的直接实现来源。

### 历史原生保全消费者

旧版本已持久受理的操作沿原执行事实、权限、MVCC 和条件提交规则收尾。新 RestartSession 只接受 preserve，复用完整 Fork 的 canonical 上下文交付。它拒绝 resume_failed_input=true，显式 false 保留不恢复失败输入的选择。旧操作已受理的 fresh 上下文重置与重启结果在同一事务提交，失败时共同回滚。已受理 native/local 请求只允许原提交者以精确原请求续接并归入 preserve；历史 compact/visible 材料保留恢复消费者。原 Segment/trace 不改写，不重复业务执行。
