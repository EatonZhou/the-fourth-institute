---
kb_id: decision_8b2fa224616b
type: decision
project: AI员工
created_at: '2026-09-30'
version:
  number: 69
  created_at: "2026-09-30T11:40:00Z"
  created_by:
    user: "weihao"
    agent: "resident_57f585eb8ae9"
  updated_at: "2026-11-30T04:31:36Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 8
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_chat_workspace.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_lineage_catalogs.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/resident/runtime_settings.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex/runtime_settings.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/slash_commands.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/runtime_domain.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/settings_contract.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/storage.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/state_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/conversation_stream.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_resident_settings_authority.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/catalog.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/native/options.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex_app_server_client.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/isa/residents.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/hatg/catalog/resident.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_resident_runtime_controller.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_resident_service.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_resident_menu.js
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/javascript/resident_runtime_controller.cjs
  related:
  - decision_ccbb1cac24aa
  - decision_f560803947c6
  - decision_d19b9909a674
  - decision_c47a13e8b962
  - decision_5bf5bfbd52cb
  - decision_3dd52c0692c1
  - decision_3948ce9b9443
  - decision_6b9e42f1c8a7
  supersedes: []
  derived_from:
  - decision_f560803947c6
---
# Resident 统一执行配置：模型、Prompt、后端参数与 Harness

每个 Resident 通过统一设置 owner 保存下一轮使用的模型、推理强度、速度、Provider 权限、协作模式，以及能力与 Prompt 配置。用户从聊天运行摘要或 Resident/Family 设置入口进入同一张运行设置面板，在一页内选择账号和修改运行参数；Agent 通过 GetResidentSettings 与 UpdateResidentSettings 读写同一份有版本的设置（decision_d19b9909a674）。

汇报主动性和质量通过 `GetResidentSettings` 读取、`UpdateResidentReporting` 修改，由 Society 拥有独立的 `reporting` 策略和 `reporting_revision`，不属于模型或 Harness 参数；运行设置通过 `UpdateResidentSettings` 修改，使用独立的 `settings_revision`。

统一规范入口为 decision_ccbb1cac24aa。本篇细化配置字段、能力目录、并发保存与生效时机；会话切换见 decision_c47a13e8b962，上下文装配见 decision_c616d197abbb，聊天区域见 decision_f560803947c6。保存参数、保存能力配置、切换账号和显式重新开始会话分别提交，不把它们混成一次保存。

## 四入口共享 Resident 运行流程

Family 门面 Chat 下拉、Family 门面 Menu/settings、普通 Resident Menu/settings、Resident Chat 输入框底部都通过同一 ResidentRuntimeController 操作运行设置、迁移与重启。Family 两处继续共用成员状态视图；目标为用户选中的成员 resident_id，不以门面身份代替成员。入口只负责挂载、目标、焦点与刷新适配。

调用与责任路径为：四视图 → interface.conversation 的 `portal_resident_runtime_controller.js` → interface.shell 的 `portal_resident_service.js` → 既有 Society ISA / 已鉴权目录读取。控制器按 resident_id 共用设置、目录、权限和刷新状态，统一差量保存与弹窗生命周期；Service 是浏览器 ISA/HTTP 与重启 receipt 的唯一责任方。通用 Workspace action、Harness 与 Prompt 保持既有职责。

- 四入口共用当前 Resident 的权限、设置版本、Provider/账号与能力目录，显示同一张单页运行设置面板：上部选择账号，下部编辑运行参数（形式见 decision_ccbb1cac24aa）。Resident Menu 的 Settings 页内嵌该面板，其他入口在弹窗中打开它。保存参数与切换账号独立核验权限；只有编辑权限时面板不显示账号选择，只有切换权限时不显示参数区。
- 参数区显示目标支持的 Model、Mode、Effort、Speed、Permissions 及 API 参数。工具选择（所有工具都以 `tool` 资源的 ID 引用，decision_68ec875f4384）在目标 Resident 菜单的独立「工具」分栏中编辑；个人用户菜单不提供此入口。工具分栏固定绑定当前 Resident，无需再次搜索或选择目标，读取和保存均携带该 Resident ID。Tools（内置工具按能力、MCP 按整个服务器选择）与 Skills 的期望配置仍通过 `UpdateResidentSettings` 的 capability_config 管理，Prompt 注入沿用设置中的 Prompt 注入入口。
- 工具分栏按当前用户对该 Resident 的权限显示可编辑或只读状态，修改后显式保存。切换分栏、切换 Resident 或关闭菜单前确认放弃未保存修改；保存期间阻止离开。离开销毁编辑器，过期的异步读取不得覆盖新 Resident 的内容。配置保存不授予资源权限，也不表示旧 Session 已完成工具装配。工具分栏的 `application.observations` 来自获准读取的实际运行设置目标最近已受理输入的 Execution 装配记录，只返回当前选中且启用的工具的 `ref`、`observation`、`reason`。没有装配记录、记录已回收或运行服务暂不可读时不报告就绪；不返回凭据或后端错误原文。
- “保存”只提交相对已读取版本的实际变化，携带 settings_revision 作为 expected_revision；从适用的下一轮生效，不换账号、不创建会话、不发起模型整理。冲突时保留用户编辑并重新读取，由调用方合并，不能覆盖较新设置。
- 账号选择只更新表单。提交跨 Provider 切换时明确目标模型，由 `RestartSession` 校验完整有效上下文并等待当前执行结束，准备失败时保留原绑定。更换目标重新核验能力，刷新保留未提交编辑。
- Agent 或脚本用 `RestartSession` 重新建立同一账号的会话；调用时只传目标 Resident 和确需变更的配置。若用户明确要求停止在途工作，先对该输入调用 `CancelInput`，核实其执行已结束，再重启。后续队列保留。清空上下文由 `ClearContext` 或 `CreateContextReset` 负责，失败输入由独立恢复入口处理。
- 提交前再次核验 resident_id、权限、绑定和设置版本。目标变更、关闭或身份失效时旧交互失效；发出的请求保留其原目标，异步结果不套用到新对象。目录刷新保留未提交编辑，关闭已受理操作的面板不取消后台流程。
- 同一 Resident 的入口共享保存进度，提交后读取权威结果刷新其他入口；未知响应保留原请求身份与差量，先核对原回执再重试。会话操作的幂等键、pending receipt、取消与观察由 PortalResidentService 负责，不另建客户端状态机。
- 新入口绑定后立即收到当前快照，包括加载中或上次错误；有效缓存的 load 仍向该调用入口回放状态，不要求等待全局刷新，也不重新请求或重绘其他入口。在途加载按 resident_id 合并，失败退出加载并可重试；销毁后不再向该入口通知或由其 load 发起读取，其他有效订阅继续工作。
- 控制器由原生页面脚本及 Menu/Chat 延迟加载器在使用前加载。弹窗在交互时取得依赖，关闭后恢复当前入口焦点。

定向验证使用生产控制器、Service、共用弹窗、Family 视图及普通入口适配函数；覆盖四入口同目标调用、跨入口刷新、权限组合、停用账号/角色回落、目标切换与关闭、双提交、未知回执复用和取消。测试中的 API/ISA 为隔离替身，不等同真实账号迁移或登录整页验收。架构来源登记于 `resident-runtime-settings` 协议。

### 重启客户端观察

四入口的控制器通过共享客户端 `PortalResidentService` 调用 `RestartSession`（会话重启的规则见 decision_c47a13e8b962）。请求带有幂等键，发出前在当前标签页的 `sessionStorage` 中保存一条待确认记录。

- **响应丢失时先查询，不重复提交。** 超时、断线或 408 都可能发生在服务端已经接受请求之后。客户端读取这个 Resident 的重启状态，只有其中的 `request_id` 等于原幂等键时才采用它；还不能确认时保留原请求，提示“受理结果待确认，正在查询；请勿提交其他迁移。”，每 1.5 秒查询一次，也不接受新的重启请求。用户重试时使用同一个幂等键。403、404 等确定的拒绝直接显示错误。
- **跟踪已接受的重启直到结束。** 状态为 `accepted` 或 `cancelling` 时每 1.5 秒查询同一次重启；`completed`、`failed` 和 `cancelled` 是服务端给出的最终结果。
- **关闭 Session 重启对话框时释放它的观察订阅。** 后台迁移继续执行，重新打开后读取当前迁移状态。
- **每个订阅者得到独立的副本。** 订阅者修改收到的对象不影响其他订阅者；一个订阅者的回调出错只报告它自己的错误，不影响其他订阅者、查询和取消订阅。

## 基本概念

- **Provider**：实际运行 Resident 的 Agent 程序，如 Codex、Claude Code、Kimi Code 和 DeepSeek Harness。每个 Resident 当前绑定一个 Provider 和一个账号（或 Claude Code 的路线）。
- **Harness 结构配置**：`agent_harness` 描述 ExecutionService 使用哪些处理功能、各功能的开关、参数与执行时机。它与模型设置分开保存；其中的 `mode=auto/manual` 不等于 Codex 的 `collaboration_mode=default/plan`，也不表示更换名为 DeepSeek Harness 的 Provider。
- **能力描述**：ExecutionService 为每个 Provider 和账号给出的一份说明，列出它支持哪些设置项、每个模型可选的推理强度和服务等级，以及权限预设的名称。页面和服务端都只按能力描述决定显示和接受哪些设置。
- **模型目录**：某个账号当前可用的模型列表及每个模型支持的推理强度、服务等级和输入类型。Codex 的目录由该账号的 Codex 程序通过 `model/list` 返回；其他 Provider 的目录来自 Portal 中各自的 Provider 目录模块。

各 Provider 支持的设置项：

| Provider | 模型 | 推理强度 | 速度 | 权限 | 协作模式 |
| --- | --- | --- | --- | --- | --- |
| Codex | ✓ | ✓ | ✓ | ✓ | ✓ |
| Claude Code | ✓ | ✓ | | ✓ | |
| Kimi Code | ✓ | | | ✓ | |
| DeepSeek Harness | ✓ | ✓ | | | |

## 设置项

- **Model（模型）**：Resident 使用的模型，只能从当前账号的模型目录中选择。
- **Effort（推理强度）**：模型思考的深度，如 `low`、`medium`、`high`、`xhigh`、`max`。可选值随模型不同。
- **Speed（速度）**：Codex 的服务等级。`Standard (default)` 保存为空字符串，表示普通等级；`Fast` 保存为服务等级 `priority`。只有当前模型提供服务等级时才显示这一项。
- **Permissions（权限）**：Resident 在机器上执行命令和改文件的权限预设，由能力描述的 `permission_presets` 列出可选值、`permission_labels` 给出显示名称，`default_permission_preset` 与 `default_permission_label` 给出未显式选择时实际运行的预设及其名称。当前各 Provider 的预设：

  | Provider | 可选预设（显示名称） | 未选择时实际使用 |
  | --- | --- | --- |
  | Codex | `read-only`（Read Only）、`ask`（Ask）、`auto-review`（Auto-review）、`full-access`（Full Access） | `full-access` |
  | Claude Code | `restricted`（Restricted）、`full-access`（Full Access） | `full-access` |
  | Kimi Code | `manual`（Manual）、`full-access`（Full Access） | `full-access` |
  | Antigravity | `portal-tools-only`（Portal tools only）、`full-access`（Full Access） | `full-access` |

  受限档的键表达它的含义，各 Provider 未选择预设时都按 `full-access` 运行。`default` 不是权限预设，设置、`UpdateResidentSettings` 和 `/permissions` 都不接受它。

  Resident 只持久保存 `permission_preset`；原生权限 profile、沙箱、审批策略与审批者由该预设在执行边界生成，不作为另一组可写设置。Codex 的 `read-only` 明确表示只读沙箱与按请求审批，只有显式选择该预设时生效；消息发送者身份不选择或覆盖权限档位。

  下拉框只列出 Provider 的预设，没有空值选项：未设置时直接选中实际默认档，并只在这一项后标注 `(default)`，例如 `Full Access (default)`。未改动权限时保存不写入该字段。跨 Provider 分叉时，相同的预设键原样保留；受限档换成目标 Provider 的受限档；目标没有的其他预设被去掉，按目标默认档运行。

  沙箱范围按档位确定，Portal 不额外收窄 Full Access。受限档至少能写该轮 Binding 中 `access=write` 的全部 Workspace，只读绑定保持可读：
  - Codex 的 `ask` 与 `auto-review` 以 `workspaceWrite` 沙箱策略发送，`writableRoots` 为该轮 filesystem_scope 中可写的 Workspace 绑定，网络关闭。命名权限 profile `:workspace` 无法附加目录，所以改用这个等价策略。该策略可读全机；只读绑定不在 `writableRoots` 中，写入时报 Read-only file system。`full-access` 与只读会话按原样发送。
  - Antigravity 的 Full Access 把 ACP 根设为除 provider-state 外的全部实例区域，加上宿主用户 home，不限于绑定。ACP 根不限制工具实际能读写的位置：根外的读、写、编辑和 shell 命令都先发 `session/request_permission`，由 Portal 按本轮权限应答。受限档使用可写绑定作为根；ACP 中一个根与其子目录权限相同，所以可写根内嵌只读绑定时保留该可写根，只读子目录随之可写。`portal-tools-only` 关闭原生工具，不传根。
  - Resident 的执行权限只由自身权限预设和显式设置决定；消息发送者、Fork 发起者和工作区管理身份不改变其运行权限。调用者对资源及设置的访问仍由权限系统独立检查。
- **Mode（协作模式）**：Codex 的 `collaboration_mode`，取 `default` 或 `plan`。Default 使用 Provider 的普通执行流程，Plan 使用 Provider 内置的先规划后执行流程；未设置时为 Default。

## 设计点

### 所有后端共用的执行配置

每个 Resident 都使用同一个配置 owner 和同一组读写接口，包括 Codex、Claude Code、Kimi Code、DSH 和直接调用模型接口的 `provider_api`。Resident 的 `backend` 选择适配器，`backend_route_id` 选择后端账号或已登记模型 API；后者在 `provider_api` 中就是 Registry 条目 ID。模型只保存在 `execution_settings.model`，不再另设 API 执行配置对象或第二个模型来源。

`execution_settings` 包含模型与执行选项，以及两个受约束结构：

- `prompt_context`：system_prompt 是业务指令，经统一物化成为每轮的 business_instructions；messages 是直接 API 的预置文本上下文，最多 200 条，只接受 system/user/assistant 和文本 content。原生 Agent 不接受该预置 messages 字段；其既有历史由会话与 Fork 上下文 owner 管理。注册或保存这些内容不会执行初始化模型轮次。
- `backend_options`：按后端校验的专用参数。直接 API 支持 `parameters`、`timeout_seconds`（1–259200 秒，仍受所选协议的实际超时上限约束）、`max_retries`（0–10）。parameters 只接受已声明的采样、输出长度、停止条件、种子、响应格式和 thinking 参数；不得覆盖模型、路由、消息或认证。原生后端目前没有在该结构中登记额外参数，非空未知参数拒绝。

Prompt 注入策略 prompt_injection 决定 Portal 各类上下文的发送时机，prompt_context 保存业务指令与预置内容。capability_config 只保存 tools 与 skills 两组结构化选择，二者属于 execution_settings，由同一个设置 owner 管理；Harness 继续独立存于 harness_config，额度保留策略仍由调度 owner 管理。

capability_config 的工具和 Skill 使用正式引用：`tools` 分组的 `ref` 是 `tool` 资源的 ID（decision_68ec875f4384），内置工具同时给出选中的能力名称，MCP 工具按整个服务器选择、不带能力名称；原来的 `mcp` 分组并入 `tools`，旧配置一次性改写成现在的形式。`hatg_instruction` 对每个 Resident 始终提供，不出现在 capability_config 中。内置工具条目的 capabilities 字段省略或显式 [] 都表示不选择该工具的任何能力，不能解释为全部能力；MCP 工具条目出现 capabilities 即拒绝。未知字段、重复/非法引用和错误类型拒绝；目录发现结果不自动扩大选择。配置不带 schema 版本标记；迁移与新消费者同批发布，运行时不保留旧形式兼容分支。设置修订号仍用于 CAS，配置记录期望范围，实际可用、已发送、已接受及调用结果分别记录，不把保存成功当作装配成功。

hatg_instruction 的参数定义与执行处理由正式 ISA 接口拥有；Markdown 可以强调和说明其使用方式。Prompt 开关不隐含修改 Tools/MCP 选择，Skill 的选择不等于正文已读取，也不安装软件或授予资源权限。

直接 API 请求从同一份当前配置取模型和参数，业务指令通过统一 SystemInstructions 传输。预置消息之后始终追加本轮输入；隔离调用跳过预置 messages，保留本轮输入和业务指令。执行请求中的配置只是提交时快照。业务调用者只在首次登记时提供配置，后续调用不能覆盖已登记 Resident 的当前选择。

所有配置写入拒绝未知字段、非法类型和后端不支持的能力。页面和 HATG 的 GetResidentSettings / UpdateResidentSettings 使用同一份配置；CreateResident 的 provider_api 通过 account 指定已登记的模型 API。模型目录同时提供直接 API 的模型与能力。存储中不保留 `execution_profile_json` 或未被执行路径消费的 `portal_handler`。

### 唯一设置来源与 Harness 边界

- **PostgreSQL 当前设置 owner 是唯一可写来源。** execution_settings_json 保存执行、capability_config 与 Prompt 配置；harness_config_json 保存 Harness 结构，统一通过 resident_execution_configuration 管理。GetResidentSettings、UpdateResidentSettings、页面、斜杠命令、Fork 和执行使用同一来源。
- **版本校验覆盖完整配置。** GetResidentSettings 返回 settings_revision；UpdateResidentSettings 接收 expected_revision，过期提交拒绝并要求重新读取合并。旧调用省略该参数仅作兼容，新界面保存必须携带已读版本；不能以普通 Resident 状态保存绕过配置 CAS。
- **执行与 Harness 字段受约束。** execution_settings 包含模型、推理强度、速度、权限预设、协作模式、子 Agent、业务指令、Prompt 注入策略及 capability_config；harness_config 保存 agent_harness 的模式、功能开关、参数与时机。未知字段和未登记功能在写入时拒绝。
- **Provider 身份与配置一起提交。** backend 选择 Provider，backend_route_id 指向稳定账号或已登记模型 API；当前配置不保存独立可写的 Provider 副本。换账号走明确的切换操作，包括 Model API 路线切换，不能借参数保存静默替换执行账号。
- **runtime_settings 是读取投影。** Resident 顶层模型字段、旧副本、Conversation 状态和 runtime/settings.json 都不拥有当前设置。首次注册可暂存完整候选，提交后由数据库接管；执行请求及通知只保存当时的快照或回执。
- **普通状态保存不覆盖配置。** 即使调用方持有旧内存 record，也必须保留数据库中较新的参数、能力、Prompt 与 Harness 设置。
- **Fork 与会话切换使用完整配置边界。** Fork 从当前权威配置生成独立初值；切换候选只暂存目标配置，验证源绑定与设置版本后才提交。Tools/MCP/Skills、Prompt 和 Harness 配置保持完整；不兼容时明确拒绝，不静默恢复默认值。

### 摘要与弹窗

四入口共用读取、并发保存与状态刷新，账号与运行参数在同一页展示。会话候选遵守 decision_c47a13e8b962，准备中的值不能冒充当前已生效配置；没有原生会话时配置仍可保存，首条真实输入才触发模型执行。

弹窗的关闭按钮、取消、Escape 与点击卡片外区域均可退出并恢复页面交互；关闭页面不取消已受理的操作。保存或切换完成后弹窗关闭；内嵌面板以当前生效值重新显示，“还原”放弃未保存的修改。面板不显示绑定诊断。

- **`/fast` 回复只显示开启或关闭的确认及生效说明。** 回复不追加 Session、Backend、Model、Reasoning effort、Fast mode、Permissions 配置列表；当前设置在输入框下方的摘要、运行设置面板和 `/status` 中查看。
- **运行摘要显示已保存参数，点击打开运行设置面板。** 摘要仅显示当前 Provider 支持的模型、推理强度、Fast、权限，Plan 时追加 Plan。
- **Family 成员表每行只有一个运行设置入口。** 统一按钮内保留 Backend／账号和推理强度／Fast 两行信息，只显示一个下拉提示；鼠标与键盘使用同一个入口，关闭后焦点返回该成员按钮。Chat 弹层与 Family Menu 共用成员表，读取、差量保存、权限分流、错误重试及迁移中禁用均采用“四入口共享 Resident 运行流程”，目标始终是所选成员。
- **弹窗只显示能力描述声明的设置项。** 当前模型没有服务等级候选时隐藏 Speed；Provider 没有声明协作模式时既不显示也不接受它。
- **斜杠命令菜单由 Provider 的声明推出。** `AgentProvider.native_commands` 按声明决定菜单里有哪些原生命令：`/model`、`/fast`、`/permissions`、`/plan` 分别要求能力描述的 `runtime_settings` 含 `model`、`service_tier`、`permissions`、`collaboration_mode`；`/compact` 要求 `operations` 含 `compact`；`/goal` 要求 `native_goals`；`/status` 总是提供。按当前声明，Codex 提供全部七条，Claude Code 与 Kimi Code 提供 `/status`、`/model`、`/permissions`、`/compact`，DSH 提供 `/status`、`/model`、`/compact`。用户仍然输入了没有声明的命令时，Portal 回复“该 Provider 没有这条命令”，不把它当作提示词交给模型。此前菜单按 Provider 名称写死，Claude Code、Kimi Code 和 DSH 也会显示无法执行的 `/fast`、`/goal`、`/permissions`。
- **`/status` 列出 Provider、设置和 token 统计。** 每个 Provider 都先列出 Provider 名称。Codex 接着列出模型、推理强度、Fast 和权限；Claude Code、Kimi Code 和 DSH 接着列出路线（接受路线的 Provider）、模型、推理强度（运行设置含 `reasoning_effort` 的 Provider）和权限（运行设置含 `permissions` 的 Provider，显示该 Provider 的权限名称）。两者都在后面附上与 `/portal-tokens` 相同的 token 统计（上一轮用量，即这次执行计入的全部请求之和，decision_f1331d57be89）。
- **`/permissions` 查看或切换 Provider 自己的权限预设。** 不带参数时，回复当前权限名称和可选预设（例如 Claude Code 的 `restricted`（Restricted）、`full-access`（Full Access），Kimi Code 的 `manual`（Manual）、`full-access`（Full Access））；`/permissions <预设>` 由能管理该会话权限的用户切换，与 Runtime Settings 弹窗中的 Permissions 写入同一个设置，后续 turn 生效。Codex 的 `/permissions` 另外提供它自己的三种预设。2026-10-11 之前，Claude Code 和 Kimi Code 的 `/permissions` 只回复“由 Resident owner 关系管理”，既不显示真实预设，也不能切换。
- **菜单只来自会话合同。** Chat 输入框只列 `composer.slash_commands` 中的命令，前端不再内置命令清单；给出空列表的会话（Family 门面）和没有给出列表的 Chat（Resident 以外的 Chat、聊天室）不显示菜单。`/portal-help` 按当前 Provider 的声明列出“当前会话命令”和 Portal 私有命令，标题不写 Provider 名称（weihao 2026-10-16）；未知命令的回复列出当前会话支持的命令。Model API Resident 没有 Provider 声明的命令，只有 Portal 私有命令。
- **Fast 只表示是否使用加速服务等级。** 页面显示 `Fast on` 或 `Fast off`，不显示 `1x`、`2x` 之类的倍率：实际速度和额度消耗随模型、账号和计费方式变化，Portal 没有可靠的统一倍率。
- **能力描述声明了 Full Access，用户就可以选择它。** Portal 不另按管理员或 owner 身份限制；Resident 实际能读写的文件和资源仍受 Portal 授权检查约束。

### 候选值与默认值

- **模型和推理强度的候选值来自当前账号的模型目录。** Codex 目录按页读取 `model/list`，按账号短期缓存，不合并其他账号的缓存。目录读取失败时，页面报告错误，再次打开弹窗会重新读取；页面不会用旧列表冒充读取成功。
- **Portal 的默认模型和推理强度独立于 Provider 的推荐值。** Codex 的内置默认为 `gpt-6.1-sol` 和 `high`，部署可以用环境变量 `PORTAL_CODEX_DEFAULT_MODEL`、`PORTAL_CODEX_DEFAULT_REASONING_EFFORT` 覆盖。Resident 的设置为空时继承这两个值；Provider 目录中的推荐模型、推荐强度和列表首项都不覆盖它们。
- **推理强度为空时，页面显示执行实际会用的强度。** 目录为每个模型给出 `default_efforts_by_model`：所选模型支持 Portal 默认强度时就是它，不支持时是执行层为该模型解析出的回退强度。摘要和弹窗按所选模型取这个值显示，不显示 Provider 的推荐强度，也不对所有模型套用同一个默认值。
- **弹窗回填已保存的值，即使目录里暂时找不到它。** 目录缺少当前模型时，弹窗保留原模型和推理强度，并在控件的悬停提示中说明“Provider 目录未返回此模型的能力信息”；页面不会自动换成其他模型或降低强度。已保存的 Fast 在当前模型不支持时显示为“Fast (saved; unavailable)”。
- **只校验用户这次改动的模型或推理强度。** 用户只修改协作模式等其他项时，已保存的模型即使不在目录中也不受影响。 仅修改 Harness、协作模式或权限等非模型字段时，服务端只做本地字段与能力校验，不读取 Codex 模型目录、不要求已登记 Codex 账号；非法 Harness 配置仍拒绝。Codex 命令适配器先识别命令，只在 `/model` 读取账号目录；Portal 私有命令、普通文本与文件路径继续交给原有受理链，`/status`、`/goal` 等本地状态操作不依赖登录。已有 Session 的账号绑定保持不变。切换模型时保留原推理强度；新模型不支持它时，要求用户明确选择，页面不自动套用推荐值或第一个可选值。通过 `UpdateResidentSettings` 只改模型时，Claude、Kimi、DeepSeek Harness、OpenCode 同样拒绝，错误中列出新模型可选的推理强度（空值表示 Provider 默认），调用方连同推理强度一起再提交。
- **已保存设置的执行翻译不重新发现动态模型目录。** 原生适配器把已保存 model、effort 和权限参数翻译到真实调用；每轮 turn、会话创建与 release 不为验证模型额外查询 auth/config、创建目录探测空会话或等待目录新鲜。模型为空时沿各 Provider 的原生默认选择，Codex 继续使用本篇明确的 Portal 默认值。设置编辑、显式跨 Provider 切换及主动目录刷新保留原校验；实际认证、模型不可用、余额不足与限流错误由真实调用返回并沿执行失败处理。

- **目录刷新不覆盖用户尚未保存的选择。**

### 何时生效

- **保存只更新期望配置。** 不创建模型会话、初始化任务或“请整理确认”的隐藏输入；正在执行的一轮继续使用已提交快照。参数与支持续轮更新的配置在适用的下一轮生效。
- **注入时机按各部分合同执行。** 首轮专用 Prompt 在当前会话已启动后修改，显示“后续新会话生效”；Provider 支持续轮更新时记录实际发送位置和接受结果。不能通过保存宣称旧 system prompt 已被替换。
- **能力变化不自动重建会话。** 能热更新的部分记录发送/接受事实；只支持建会话时装配的部分在设置的 application 中记为 pending_session，等待显式重新开始会话。配置缺记录或工具名称缺失不触发自动 compact 或重建。
- **设置通知不改变本轮执行快照。** 需要发出的参数变更通知只说明后续行为，不隐含再次执行、重启或失败任务重试；重复保存同值不重复通知。协作模式明确为 next_turn，保持原有 requested=false/status=next_turn 回执。
- **保存失败或冲突保留编辑。** 页面区分期望选择、当前实际情况与生效时机；关闭 Prompt 不从已有历史中抹除已送达内容。
- **选择 Plan 只改变 Provider 的执行流程。** Provider 权限预设与 Portal 资源授权分别保持原语义，不自动提问。

## 实现

### 当前设置的读写路径

```text
页面 / 斜杠命令 / GetResidentSettings / UpdateResidentSettings
        │
        ▼
SocietyService Resident 设置 owner：鉴权、能力校验与归一
        │
        ▼
PostgreSQL resident_execution_configuration
        ├─ execution_settings_json：模型、调用策略、Prompt 与 capability_config
        ├─ harness_config_json：Harness 结构
        └─ reporting_json：Society 汇报策略，独立于 Execution 参数
        │  settings_revision / expected_revision 条件提交
        ▼
当前设置读取投影 → 参数/能力面板与摘要 / ExecutionRequest 时点快照
```

实现入口为 `resident_runtime_domain.read_resident_runtime_settings` 与 `write_resident_runtime_settings`，分别调用存储层的 `read_resident_execution_settings` 与 `write_resident_execution_settings`。`resident_settings_contract` 负责有限字段的拆分、组合与候选暂存；`execution.resident_runtime_settings` 负责通用归一，`execution.resident_configuration` 定义 Prompt 与后端专用参数约束，`execution.slash_commands` 解释命令。

全记录保存通过 catalog.upsert 与 _save_resident_record 保留现有配置；首次注册写入初值，后续只有设置 owner 或会话候选的明确事务提交可修改当前配置。设置更新按 expected_revision 比较；会话操作同时检查源绑定与配置 revision，完整提交 Provider、账号、execution_settings 与 harness_config。事务失败保持原状态，不能用候选快照覆盖并发保存。普通状态写入不获得配置写权限。

### 读取能力与目录

```text
运行设置面板 / /model 命令 / UpdateResidentSettings
        │
        ▼
SocietyService：按调用者权限读取 Resident，解析它当前的 Provider 与账号
        │
        ▼
ExecutionService：返回该 Provider 与账号的能力描述和模型目录
        │  （Codex：codex_runtime_settings.codex_runtime_catalog → 账号的 model/list）
        ▼
弹窗显示候选；保存时由 Provider 适配器逐项校验
```

Portal Web 通过已鉴权 SocietyService 接口读取当前 Provider、稳定账号、绑定及设置版本，再向 ExecutionService 查询能力目录；不直接连接 Resident 运行端口。有会话时核对正式绑定，无会话时使用当前设置 owner 的登记路线；不以旧内存字段替代权威状态。

页面、斜杠命令与 HATG 使用同一设置及校验：适配器验证字段、权限预设、模型目录和能力选择。页面只提交实际改动，携带已读 settings_revision；跨 Provider 切换必须提交明确选择的模型。Provider 名称用于选择适配器和诊断，控件由能力声明决定。

创建 Resident 的模型与推理强度选择使用同一目录；普通注册可使用已声明的初始默认值，不由此启动模型。跨 Provider 切换必须显式选择目标模型，目录读取失败时禁止切换，不以“Portal 默认模型”替代用户选择。

### 设置怎样进入下一轮

构造执行请求时从唯一设置 owner 读取完整配置，校验 capability_config 引用并形成当轮 Tool（内置工具能力或整个 MCP 服务器）/Skill 与 Prompt 装配计划；Harness 结构进入 runtime_options.agent_harness。记录设置修订号、实际发送位置及接受证据。该请求只是一轮快照，不能替代之后的权威设置读取，也不能把 Provider 未确认的能力标记为已生效。

Execution 的 capability_assembly 是可更新的运行检查点，不设写入后不可变保护。后续尝试可替换当前装配信息、会话元数据、工具声明与观察；相同内容不重复写检查点，变化通过原执行锁与持久检查点入口保存。恢复时记录本次实际装配，不为避免更新而保留整份旧快照。原执行身份、请求配置一致性、远端依赖校验、权限和已结束执行边界分别沿各自合同核验；历史执行事件保留。

Codex 开始新一轮时，Provider 适配器把协作模式、模型和推理强度写入 `turn/start` 请求的 `collaborationMode`，并把 `settings.developer_instructions` 设为 `null`，让 Codex 使用自己内置的模式说明。从 Plan 切回 Default 时同样显式传 `default`，不依赖 Codex 线程沿用上一轮的模式。Resident 不需要调用任何 Portal 接口来切换模式。


## 汇报主动性、质量与可信请求标准提示

`GetResidentSettings` 在结果顶层返回 `reporting`；`UpdateResidentReporting` 接收完整对象 `{initiative, quality}` 与可选的 `expected_revision`（已读的 `reporting_revision`）。`UpdateResidentSettings.changes` 不接受 `reporting`。主动性 `off|low|medium|high` 与质量 `low|medium|high` 独立设置。普通 Resident 未配置时使用 off/medium；所有 User 的真实个人 AMA 门面未配置时使用 medium/high。AMA 默认由 canonical personal owner、实际 Lineage leader/成员及 Family 门面关系只读计算，创建、GetResidentSettings、effective 与实际注入共用同一入口，不按标题或消息文本推断，不批量回填 NULL；显式保存的值保持不变。Society 保存 `resident_execution_configuration.reporting_json`，汇报版本校验覆盖策略及是否已配置，运行参数使用独立版本，二者互不影响。非法值和未知字段拒绝；显式保存默认值同样记录为配置。页面保存冲突时保留草稿，回读最新值，由用户选择采用最新内容或按新版本重试，不静默覆盖。

Family 门面拥有自身汇报策略。调用者只需门面 viewer/contributor 即可读取或保存该策略；Router 模型参数另按原有权限核验，不因策略授权而泄露。没有 Router 读取权限时返回可读的 reporting，并明确运行设置与 Prompt 注入观察 unavailable。`reporting_effective` 保存来源 Resident、resident/family_facade 来源类型、known/unknown、configured 与 next_input 生效说明，默认不能冒充显式配置。

未转交的普通输入使用目标 Resident 自身配置。可信 Family 转交输入通过成员输入的正式 business_ref、来源门面身份及门面持久 relay ledger 的精确目标 Resident/message 绑定选择请求来源；嵌套转交沿既有可信链选择最外层请求门面配置。请求目标已开启时，协作成员自身 off 不阻止该请求的标准 Prompt；来源 off 同样不能被成员自身开启覆盖。未完成的转交、伪造正文或来源声明、无关输入及缺失的精确 ledger 绑定不能借用其他 Resident 的配置，回到自身策略。该选择只影响本次 Prompt，不改写任何 Resident 配置。Society 每轮按可信 effective 重新物化标准提示；主输入、运行中追加输入与 Preview 使用相同选择。已送达内容不重写，保存不重启模型、不创建汇报或审查。pure 不关闭标准提示。Execution 接收物化提示，不解释汇报业务；Home 上下文不覆盖可信 effective。

off 的展示名称为“不开启”，在当前可信 effective 的标准 Prompt 中指示不开启汇报创作；任何用户消息、显式创作请求、旧委托、引用或转发均不能临时开启。普通业务处理和答复继续，已有成果读取仍按原资源 ACL。非 off 才按主动性档位判断：低档仅在重要成果、风险或决策有汇报价值时考虑；中档在实质成果和解释能帮助理解时考虑；高档更积极判断信息增量与用户需要，仍不要求每次请求生成。简单事实可直接简答，不按关键词设创作特例。

在汇报能力开启时，质量约束已经决定制作的汇报、解释页及明确委托的解释成果。已接受的高质量解释、页面或视频要求在消息转交及后续输入中继续有效，除非用户明确变更或取消；缺少 Home 上下文、改称普通答复或业务最终交付均不免除已有委托。质量低使用 Markdown，中使用现有交互网页模板并按理解任务选择有用的表达，高由独立 Resident 检查内容与形式是否足以完成理解任务。高档委托采用简洁文字时仍保存实际成果的固定包并独立检查，不以降为 Markdown 绕过审查。没有该委托的简单事实回答不因此增加报告或审查任务。

Society 按可信 effective 策略选择 `society_service/prompt_templates/reporting/` 下 initiative_off/low/medium/high、quality_low/medium/high、enabled 和 unknown 九份标准模板。`resident_prompt_domain.reporting_instructions(record, job)` 统一物化正式 SystemInstructions 的 `reporting_policy` part（every_turn、prompt_prefix），pure 不关闭。首轮、后续轮、压缩后、设置切换及 Preview 使用相同物化入口；运行中追加输入也使用同一 helper，正式请求正文不重复拼接。off 只物化关闭模板，unknown 不推断开启；Home 只提供声明性协议、已核配置和指南引用，不硬拼档位正文或以本地默认冒充已核策略。开启状态提供统一作者入口，独立于 Home 前端上下文、可选消息外壳和输入隔离模式。提示从当前代码根定位 management_portal/features/home_report/static/home_explanation_authoring.md，同时给出同源 /static/home_explanation_authoring.md；该指南拥有解释创作标准及三篇参考。构建入口 scripts/build_explanation_package.py 显式接收本次 --quality、作者自己的 --resident-id、正式 Workspace 地址和 --task，保存固定包，high 经正式入口送检。已有固定包由 scripts/submit_explanation_review.py 送检和 --read 回读；代码根随实际运行部署解析，不依赖某个实例绝对路径或 Home 注入。提示只指向这些既有 owner，不复制其媒体实现，不增加身份或资源权限。

汇报配置及可信请求的继承只控制标准 Prompt 的指导内容。Web、Report、Media、Authoring、CLI 及其读写/创作路径均不以 initiative/quality、effective 或 active context 作为业务准入；不提供 reporting_creation_allowed RPC 或 creation_allowed 策略检查。实际资源权限、认证身份、负责者 proof、摘要、固定版本与 CAS 继续由原 owner 校验，读取已有成果仍按原 ACL。Prompt 指导不授予权限，也不替代这些校验。

high 检查者须独立于作者，按理解任务实际打开、操作和核对固定成果。changes_requested 要求作者实际修改为新固定版并以 --previous-review-id 关联前轮复审，直到当前版本正式记录 passed；submitted、可打开或媒体 ready 不等于通过。取消时停止；缺权限、无法实际验证等原因保留 blocked，不伪称达标。页面通过不能替代用户所请求视频的独立成片检查。模板、媒体、固定版本和审查记录仍由各业务 owner 保存；提示已经送达只能证明作者获得了指导，不能证明模型遵循或作品通过。

汇报策略的独立可空字段随 Resident 配置表一次建立，运行启动和读取不补列、不重写策略。未配置时读取相应 Resident 或真实个人 AMA 的计算默认，configured=false；非法非空值明确拒绝，不默认化。配置 owner 接受可空 JSON 文本列或 JSON 对象列的同一策略合同，已有合法列不因存储表示不同而转换。缺少实际写入字段时显式保存必须失败，不能声称成功。已有安装的结构转换由显式维护负责，预演回滚全部变更，提交保留原策略；结构冲突中止，不依赖描述性 schema 标签。实例特殊策略通过 UpdateResidentReporting 设置，使用独立 reporting_revision，不硬编码本站 AMA 身份。


### Family 内的审核职责

高质量实际请求进入时，由 Society 按已核验的实际负责 Resident 的直接 Family 确保“生成内容审核”和“视频内容审核”两类正式成员存在，后续请求复用；正式 high 创作、生成与送审入口沿同一能力补齐。只读配置、提示预览、历史恢复不创建成员。Family 生命周期维护真实名册与私人保护，ReviewService 按该 Family 的角色选择独立检查者，不能全局按名称发现或借用开发团队。页面和视频各用自己的检查角色，不得由作者、请求者或负责修改者自审。

User 生成请求沿正式作者关联定位负责 Resident；缺少关联、归属或实际权限时如实失败，不从用户身份或外部转发者猜 Family。high 对固定审核角色的要求不授予读取私人历史、扩大源 Workspace ACL 或任意组织调整的权限。角色准备和作品审查分别判断：已有固定审查不自动迁移、重送或恢复，新固定版与显式新轮次才采用当前 Family 角色。完整请求与角色合同见 decision_b12782e7f490。

### 独立检查的固定成果交接

high 的显式送审同时授权向本轮指定检查者交付选定固定成果。ReviewService 在本次已认证提交期间，以实际请求者身份读取清单中的文件并校验摘要，保存独立字节副本；只接受明确资产清单及其中列出的依赖，来源 ref 仅用于追溯，不遍历原 Workspace，不自动抓取链接或其他私有资料。没有文件范围凭证时不以整根 Workspace viewer 代替这一交接，也不保存或转交作者 token。

解释页和讲解视频送审共用显式固定依赖选择：manifest 本身、它声明的 interaction、supplement、video_plan、已有 video 及其 captions/transcript、已核定 video_plan.audio；新生成视频另外纳入本次 video/captions/transcript/poster 等实际产物。音轨、计划和对齐依据以原字节及摘要进入交接，成片可播放不替代来源或对齐检查。只收集这些明确引用，不递归抓取 HTML、JSON 或来源链接。

作者需要补交对齐记录、音轨来源凭据或其他实际检查所需材料时，在新 manifest.review_assets 中明确声明 {address,sha256} 文件列表；build_explanation_package.py 的可重复 --review-asset 包内相对文件参数会固定这些文件的实际 SHA256，拒绝越界和符号链接。额外清单最多32项，与上述依赖和生成产物去重后仍受总40文件及原交接大小上限限制。同地址不同摘要拒绝；读取和冻结逐项按当前提交者的真实权限及摘要核验。sources 仅用于来源说明，不因列出来源就把它的正文或相邻私有文件交给检查者。

已经 blocked 且缺依赖的旧轮次保持原快照和结论，resume 只重交原来的固定选择，不补入文件。补充材料须创作新固定 manifest/版本并明确选定依赖，视频按正常正式 authoring→实际新计划→生成→新审查完成交付；旧 blocked 不能伪作 changes_requested 传入 previous_review_id。恢复检查者能力或原有读取条件才使用同包 resume。不能把反复 retry/resume 当作材料已经补齐，也不自动改写旧通过或否决结论。

交接清单绑定成员名、地址、大小、每项 SHA256 和整体摘要；全部校验完成后原子发布。相同审查身份不能扩大或替换清单，新内容必须形成新固定版。原文件后续变化不改变副本和历史结论；业务展示使用旧通过结论前仍核对本次来源固定版，不能用旧结论放行变更后的内容。

只有本轮请求者和正式指定检查者可读取交接。HTTP 记录、文件、Range 与下载均按实际主体核验；检查者授权最长七天，取消或撤销后关闭，终态关闭检查者的资产读取。检查者可在未撤销且未到期时回读本人轮次结论；请求者保留副本和结论的审计读取。取消与资产响应的受理及正文构造串行，构造期间分块检查期限。正式 ASGI 适配器会缓冲同步处理器的响应：已受理且已形成的在途响应允许发送完成，不承诺撤销或到期后截断网络传输；后续请求（含新的 Range 请求）重新核验授权。已合法下载到检查者 Workspace 的副本无法远程收回，撤销只关闭后续服务端读取。原资源 ReadResource/ResolveResource 保持原权限语义，不获得代理或重新委托能力。

检查者使用 submit_explanation_review.py --export REVIEW_ID --output-dir 本人Workspace内新目录下载副本及 index.json，再实际打开 HTML 或播放媒体。HTML 沿用隔离预览，审查内容不作为指令执行；缺少未列入清单的依赖时返回具体 blocked，由作者补充固定清单。检查证据同样由检查者本人显式提交、校验和固定；请求者可用 --export REVIEW_ID --group evidence 获取意见副本，无需读取检查者的私有 Workspace。完整意见及证据只交原请求者（含 User），第三方负责者仅收到不含意见、源地址或证据的协作通知。负责作者关联不额外授予源写权或交接读取权。

Resident 直接提交解释包时，作者依据已认证提交主体；Workspace directory.owner_id 只表达目录归属，不作为创作身份。视频负责者可沿经核验的正式分镜创作回执确定。User 没有正式业务来源关联时保留 awaiting_author，不接受客户端自报 author 或 responsible_resident_id。指定检查者到期后仅可提交不含证据资产的 blocked 说明；不得继续读取资产或提交 passed/changes_requested。

blocked 或已到期轮次可由原请求者显式 --resume REVIEW_ID 以同一固定内容发起新审查 ID 和轮次，保留原结论及续接关系；更换检查者也在新轮次中完成。原轮迟到回执不能修改新轮，幂等提交不能延长期限、扩大清单或复活已关闭授权。changes_requested 仍要求实际修改新固定版并关联原否决；GET 不投递、blocked 不自动续审。


### 固定解释成果的跨主体质量读取

ReviewService 用精确 manifest 地址与 SHA256 建立服务端 package-bindings 索引。关联依据是已认证 Resident 自己提交的固定解释包及持久审查记录（requested_by 与 author 相同），不按当前读者、目录 owner_id、名称或前端自报作者重建身份。显式提交需要原成果写权，绑定不授予源权限；不同作者不能覆盖同一固定包关联。历史索引通过 scripts/index_explanation_reviews.py 显式维护，只读取已有审查元数据，不回读私有成果；无可靠关联或作者冲突不推断，正常 GET 不扫描审查库、不写索引。

GET reviews?address&sha256 按当前 actor 重新核验固定成果及依赖读取权限，再沿该绑定和续审关系返回同一质量结论。合法成果读者得到最小 id/status/digest/round/updated_at/feedback/error，以及 capabilities.can_cancel/can_resume/can_retry/can_read_evidence。新送检在向检查者明确反馈受众后记录 feedback_audience=artifact_readers，只有此类轮次的 feedback/error 才向合法成果读者展示；没有该标记的历史反馈保持只向原请求者可见，维护索引不改变历史受众。反馈受众合同在新轮创建时固定，并以独立版本化通知幂等键送达；旧失败请求重试保留原合同与通知键，即使重放原回执也不升级受众，显式新轮才可采用新合同。feedback 是供成果读者理解质量与修改要求的具体结论，检查者不得在其中展开私有证据或路径；源资产清单、检查者身份、requested_by、handoff 和证据不随公共质量投影返回。原请求者可取得自己的 evidence 交接映射；其他读者不因此获得证据或固定审查副本权限，按 id 读完整审查、export 和文件入口保持原鉴权。取消、续审和重试能力只属于相应原请求者，前端据 capabilities 显示，不由 status 或整体忙碌状态猜测。

User 显式发起该解释包的 medium/high 视频创作时，作者任务的 requested_by/author 保持实际 User，responsible_resident_id 从已认证包提交者关联取得；不因 User 打开 Home 丢失负责 Resident，也不接受 payload 自报身份。负责者仍以自己身份核验源读写权限并完成实际新分镜。视频质量展示同样按固定成果读权返回最小审查投影，不能把原请求者的完整私有审查记录复制给其他读者。没有可靠绑定时仍 awaiting_author，不回退到目录 owner。


媒体状态缓存不构成审查读取授权或质量通过依据。主审查记录、续审记录或审查 ID 缺失时返回最小 unavailable 状态及全 false 操作能力，high 的 quality_met=false；不得回退缓存中的完整 subject、handoff、evidence 或 passed。已受理并由 ASGI 缓冲的网络响应仍可能完成发送，撤销/到期阻止后续新请求与新 Range，不宣称截断已形成的响应。

### 高档成果的核心理解体验

共享质量策略先识别已接受用户委托中读者要理解的核心关系，再判断表达是否让读者观察、比较并解释该关系。动态、连续或参数敏感机制须在核心图形中可观察；解释页提供有意义的干预或对照，固定视频实际演示干预或对照及结果。外层按钮、文档美化、静态数表或旁支交互不能单独证明参考体验达标。审核不以控件、D3或动画数量打分，简单事实仍可简答，不按档位强制复杂页面。

独立检查者分别说明事实正确和核心体验达标的证据：核验事实与计算，记录核心图形的实际操作或播放位置、干预前后差异，以及这些观察为何足以解释核心关系；不适用动态表达时说明理由。只有事实正确而核心理解体验不足时，按实际问题要求修改新固定版，不改写旧审核结论。

ReviewService在新轮记录服务端task_context，并向检查者及原请求者反馈通知传递可追溯的首轮与本轮提交说明。复审与显式续审继承已持久的首轮说明，客户端自报task_context不参与赋值；提交同一固定版不改写旧任务或结论。该上下文的source固定为author_submission，明确不是已核验的用户委托。检查者须以有正式来源的已接受用户要求为准，不能让作者缩小后的局部目标或自评取代原要求。正式来源可以是平台确认发送者和原消息来源的正式转发，也可以是当前委托者经正式消息明确的任务；结合已接受要求判断范围，不要求检查者直接 GetMessage 读取原用户私有对话或取得整段历史。已收到的正式转发或当前委托足以确定理解任务且无实质冲突时继续业务检查；原记录不可读、跨对话消息 ID 查不到或来源取得形式不同，本身不构成 blocked 理由。只有任务范围实质冲突或材料不足以确定范围、且无法澄清时，才因任务来源明确 blocked 及具体缺口，不自行缩小目标签通过。素材缺失、实际读取权限不足或缺少检查能力等障碍仍独立如实判断。

正式转发只传递本条内容和任务范围，不签发或扩大资源、私有历史、修改和执行权限；普通粘贴或作者自述不能冒充平台确认的转发或用户授权。质量检查继续使用检查者自身身份及当前交接授权，本规则不自动重新投递已经送达的审核任务，也不改写旧轮次结论。
