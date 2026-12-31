# Provider Adapter 的统一执行、事件与中断契约

Portal 同时接入了几种模型运行系统：Codex、Claude Code、Kimi Code、DeepSeek Harness、OpenCode、Antigravity，以及只做一次性生成的普通模型接口。它们各有自己的会话、事件和中断协议。**Provider Adapter**（适配器）是执行层中面向某一种模型服务供应方（Provider）的翻译层：它把 Portal 中立的执行请求翻译成这个 Provider 的原生调用，再把原生事件和结果翻译回来。执行编排器（ExecutionRuntime）、会话管理器（SessionManager）和持久调度器（Scheduler）因此不需要了解任何一种原生协议。

本文定义 Adapter 收到什么、返回什么、怎样上报事件、怎样处理中断和恢复，以及哪些职责留在 Runtime、SessionManager 和 Scheduler。公共契约位于 `management_portal/execution/backend_contracts.py`，错误续接与出口等待位于 `management_portal/execution/providers/continuation.py`，原生 socket Provider 的公共基类位于 `management_portal/execution/native/socket_backend.py`，各 Provider 的 Backend 各占一个模块（ `management_portal/execution/providers/codex/backend.py`、`management_portal/execution/providers/claude/backend.py`、`management_portal/execution/providers/dsh/dsh_backend.py`、`management_portal/execution/providers/kimi/backend.py`、`management_portal/execution/providers/antigravity/backend.py`，以及 `management_portal/execution/providers/opencode_backend.py`），声明位于 `management_portal/execution/providers/catalog.py`，`adapter` 字段写 Backend 的完整路径 `module.Class`。

## 从哪里调用 Provider

| 要做的事 | 公共入口 | 使用方式 |
|---|---|---|
| 让一个会话开始或继续对话 | `ExecutionService.submit(request)` | 使用 `service_type=agent_session`、`operation=turn`；需要连续对话时传持续会话的 `binding_id`。按同一个 `execution_id` 和调用身份观察状态、结果或请求取消。详见[执行请求与生命周期](/r/decision_6ad0384e020d)。 |
| 一次性调用模型 API | 同一个 `submit` 入口 | 使用 `service_type=chat_completion`、`operation=generate` 和无状态会话。 |
| 实现一种会话后端 | `Backend.execute(invocation, context) -> BackendResult` | 在 `management_portal/execution/providers/catalog.py` 登记 Adapter 和可用操作。按下文的事件、中断和恢复约定返回结果；厂商的 CLI、socket 或 HTTP 协议由 Adapter 处理。 |
| 查后端、账号和可用能力 | `ListProviders`、`ListProviderAccounts`、`GetProviderAccountSetup` | 分别查询 Provider、已登记账号及指定账号的准备状态与能力。[账号登记规范](../accounts/backend-registration.md)和[执行账号规范](../accounts/execution-accounts.md)给出管理接口。 |

会话绑定记录本次对话归属的 Provider 和账号路由；注册表声明哪些操作可用。六种会话后端均支持直接发第一轮 `turn`；只有声明 `create` 的后端支持提前创建空会话。Fork、压缩等能力见下方兼容表。能在下次输入时加载会话历史，与能在连接中断后接管正在执行的同一轮，是两个独立的能力。[会话与账号绑定](session-binding.md)

账号与后台进程也有不同的管理范围。Codex 为每个账号运行独立的 App Server，可按账号启停；Claude Code 的账号分别使用自己的登录目录，会话由共享后台管理，重启该后台会影响它管理的账号。检查单个账号的可用性和出口时，需要该账号的观察结果。各 Provider 的部署和更新范围见[运行时规范](runtime-installation.md)。

## 先认识几个概念

- **持续会话（Agent Session）**：有持续 Provider 会话的多轮执行，操作包括新建、进行一轮对话、Fork、压缩和释放。
- **一次性生成（Chat Completion）**：调用 LLM API Registry 中登记的普通模型接口，不保留会话（[LLM API Registry 与直连 Model API Backend](../accounts/model-api-registry.md)）。
- **Provider 声明**：`management_portal/execution/providers/catalog.py` 中每个持续会话 Provider 的一条 `AgentProvider` 记录，写明它支持哪些操作、哪些运行设置、是否接受账号路由、是否支持图片和运行中输入、启动指令怎样交付，以及使用哪个 Adapter、哪个账号适配器和哪个运行选项适配器。
- **调用说明（BackendInvocation）**：Runtime 交给 Adapter 的一次调用描述，不可修改。
- **回调环境（BackendContext）**：Adapter 运行期间使用的一组受控回调，用来上报事件、保存恢复状态和领取运行中输入。
- **调用结果（BackendResult）**：Adapter 成功时的返回。
- **中断目标**：Provider 已经分配、可以用来中断当前请求的原生标识，例如 Codex 的会话和轮次 ID。
- **Agent Harness**：包在一轮 Provider 调用外面的可选增强管线，负责本轮的工具与上下文治理，不拥有 Provider 会话（decision_5c62deb8253a）。

## 当前接入的 Provider

| Provider | Adapter | 支持的操作 | 说明 |
|---|---|---|---|
| `codex` | `CodexBackend` | `create`、`turn`、`fork`、`compact`、`release` | 通过该账号的 Codex App Server 调用（[共享 Codex App Server 的会话与 turn 协议](codex-app-server.md)）；支持图片、运行中追加输入、原生评审和 Goal |
| `claude` | `ClaudeBackend` | `turn`、`fork`、`compact`、`release` | 通过 Claude Code daemon 的 Unix socket 调用（[Claude Code Provider daemon 与 Session 接入](claude-code.md)）；支持图片、运行中追加输入 |
| `kimi` | `KimiBackend` | `create`、`turn`、`fork`、`compact`、`release` | 通过 Kimi Code Server 调用（[Kimi Code Provider 的 Session 接入](kimi-code.md)）；按已登记账号路由调用，图片以文件路径引用交付；支持运行中追加输入 |
| `dsh` | `DshBackend` | `turn`、`compact`、`release` | DeepSeek Harness，通过本地 socket 调用（[DeepSeek Harness Provider 的会话接入](deepseek-harness.md)）；支持运行中追加输入和子 agent；路线账号默认并发 10，与其他 Provider 相同 |
| `opencode` | `OpenCodeBackend` | `turn`、`compact`、`release` | OpenCode（npm `opencode-ai`），见下文“OpenCode 的接入方式”；提供 OpenCode Zen 的免费模型（路由 `zen_free`），OpenRouter（路由 `openrouter`），以及绑定 Chat Completions 模型 API 的 API 账号路由；支持运行中追加输入和子 agent |
| `antigravity` | `AntigravityCliBackend` | `create`、`turn`、`compact`、`release` | Google 官方 ACP 运行时与订阅账号；支持原生图片输入，普通文件沿用授权附件引用及读取工具；每轮恢复原生持久会话，Portal 工具经当次 loopback HTTP MCP 提供；不声明运行中无损交接（[Antigravity Provider 的 ACP 会话与订阅账号接入](antigravity.md)） |
| Chat Completion | `ChatCompletionService` | `generate` | 调用登记的模型接口，一次性生成 |

每个 Provider 只有表中这一个名称：ISA 指令的 `provider` 参数、Resident 的后端、执行请求、Provider 会话、用量记录和磁盘上的运行目录都用它；“Claude Code”“Kimi Code”“DeepSeek Harness”只是显示名称。

执行请求中的服务类型、Provider 和操作组合在进入 Adapter 之前就已校验；不支持的组合直接失败，Adapter 不猜测替代动作。

## 组件责任

| 组件 | 负责 |
|---|---|
| ExecutionRuntime | 会话准备、上下文附加策略、取消检查、AgentData 写入、调用 Adapter 和收尾 |
| Provider Adapter | 原生调用、操作映射、事件翻译、中断、Provider 特有的恢复 |
| SessionManager | 会话地址与 Provider 会话、路由的对应关系（[SessionManager 与 Provider Binding](session-binding.md)） |
| Scheduler 与 Worker | 领取资格、租约、运行中控制、调用 Runtime、提交终态 |
| Agent Harness | 本轮的工具与上下文组合 |

## 一次调用怎样流动

```text
ExecutionRuntime
  │ 构造 BackendInvocation + BackendContext
  ▼
持续会话服务（AgentSessionService）
  ├─ 按 Provider 声明应用运行选项（模型、权限预设等）
  ├─ Agent Harness 准备本轮工具与上下文
  └─ Provider Adapter
       ├─ 准备上下文种子（Fork 或重启后需要带入的历史）
       ├─ 翻译操作、提示词、会话和路由
       ├─ 登记中断目标
       ├─ 调用 Provider，把原生事件翻译成规范事件
       └─ 返回 BackendResult
  │
  ▼
Runtime 保存“Provider 已完成”恢复点，写 AgentData，更新会话对应关系
  │
  ▼
Worker 向 Scheduler 提交终态
```

Runtime 在调用前后都检查取消。调用期间的取消由 Scheduler 经 Worker 传到 Adapter 的 `interrupt`，Adapter 对已经登记的中断目标执行 Provider 相应的中断动作。

## Adapter 接口

每个持续会话 Adapter 实现 `Backend` 协议：

- `provider_id`：Provider ID。
- `prepare_context_seed(invocation) -> invocation`：在调用前准备需要带入的上下文种子，例如 Fork 时选定的历史消息。
- `execute(invocation, context) -> BackendResult`：完成一次 Provider 操作。
- `interrupt(backend_session_id, turn_id, backend_route_id, runtime_options) -> bool`：尽力中断已经开始的请求，返回是否发出了中断。Worker 失联后，新 Worker 也用它停下旧 Worker 留下的 Provider 工作（decision_8ac0b5a6c0e5）：`runtime_options` 带 `interrupt_active_turn` 和 `abandoned_execution_id`，轮次 ID 可能为空。这时 Codex 中断 thread 正在进行的一轮，DSH 用执行 ID 推出轮次和新会话 ID，Claude Code 按会话键中断，Kimi Code 中止会话。

接口允许同步实现。多项执行之间的并发由 Worker 进程和 Scheduler 容量隔离。Chat Completion 由 `ChatCompletionService` 实现同样的执行与中断入口，走同一个 Runtime 结果边界。

### 调用说明（BackendInvocation）

| 字段 | 含义 |
|---|---|
| `request` | 已经校验的执行请求 |
| `session` | SessionManager 解析出的会话快照 |
| `user_prompt` | 本次用户输入文本 |
| `system_context` | Runtime 已经组装好的系统上下文 |
| `attach_system_context` | 本次是否要把系统上下文发给 Provider |
| `is_new_backend_session` | 本次是否创建新的原生会话 |
| `recovery_checkpoint` | 恢复所需的持久恢复点 |
| `harness_tools` | 本轮的 Harness 工具定义 |
| `available_harness_tool_names` | 这个会话已经确认可用的 Harness 工具名 |
| `tool_batch_processor` | 处理 Portal 自己执行的工具批次的可选回调 |
| `provider_event_processor` | 观察 Provider 原生事件的可选回调 |
| `provider_error_recovery` | Provider 出错后的恢复策略 |

Adapter 不重新选择会话地址，也不修改 Scheduler 的容量键。恢复点用来判断 Provider 这一步是否已经完成，或向特定 Provider 提供恢复所需的状态；公共字段与 Provider 无关，Provider 独有的数据放在 `provider_recovery_state` 中。

### Resident 会话环境变量

六个 agent Provider 都接受执行请求中的 `runtime_options.resident_environment`。Portal 按 Resident 生成这张字符串表。创建、继续和交接一轮时，适配器均使用本次请求的环境。空表和仅含身份的旧请求继续有效。

| 字段 | 约定 |
|---|---|
| `PORTAL_RESIDENT_ID`、`PORTAL_LINEAGE_ID` | 成对使用规范 ID。提供扩展字段时必须有身份。 |
| `PORTAL_WORKSPACE_<12 位大写十六进制>`、`PORTAL_<名称>_WORKSPACE` | 值为绝对路径，保留空格和 Unicode。 |
| `PORTAL_CONTEXT_<名称>` | 值为字符串，可为空。名称以大写 ASCII 字母开头，后续可含大写字母、数字及下划线。 |

同一命名空间增加字段只需修改发送端。共同校验器拒绝其他名称、非字符串值和 NUL。账号凭据、数据库连接及系统进程配置由各自的配置入口管理。

Codex 将会话变量传给线程的 shell 配置，Claude Code、DSH 和 OpenCode 将其传给隔离的工具进程。对旧版 Claude 账号服务按其声明的能力发送兼容子集。DSH 和 OpenCode 复用进程时核对环境指纹。Kimi Code 和 Antigravity 共用账号级原生进程，Resident 可通过本轮 Portal 工具 `get_session_environment` 取回同一张表。共享原生 shell 的进程环境属于账号。仅文本执行遵循原有工具策略。

验收应使用一个此前未逐项登记的上下文字段和一个含空格、中文的工作区路径，验证工具端取得原值。两个 Resident 共用同一账号时，交错读取须各自取得本轮的值。

### 调用结果（BackendResult）

| 字段 | 含义 |
|---|---|
| `output` | 规范化的模型输出 |
| `backend_session_id` | Provider 返回的原生会话 ID；无会话结果可以为空 |
| `backend_route_id` | 实际使用的路由 |
| `usage` | 本次 token 用量 |
| `available_harness_tool_names` | Provider 或 Harness 确认可以在这个会话中使用的工具名 |

Adapter 失败时抛出异常，由 Runtime 规范化为执行错误。交给 Scheduler 的最终错误码最长 120 字符，任意 Provider 文本不能直接当作协议字段。

### 回调环境（BackendContext）

| 回调 | 用途 |
|---|---|
| `emit` | 上报已经规范化的执行事件 |
| `observe_provider_event`、`observe_invocation`、`record_compaction` | 记录 Provider 事件、调用和压缩的观察，供 AgentData 保存 |
| `is_cancelled` | 查询是否已请求取消 |
| `set_interrupt_target` | 登记原生中断目标 |
| `set_turn_start_reason` | 说明这一轮为什么开始，例如首次、故障恢复、计划交接或上下文压缩后继续 |
| `set_provider_recovery_state` | 保存 Provider 特有的恢复状态 |
| `bind_input` | 记录 Provider 已经接收某次输入的原生身份 |
| `reassign_backend_route` | 新会话故障切换到另一个路由后，请执行层调整容量键 |
| `observe_context_usage` | 上报当前上下文占用 |
| `has_turn_control_provider`、`next_turn_control`、`record_turn_control_result` | 领取 Scheduler 保存的运行中输入或本轮设置更新，并报告投递结果 |

这些回调让 Adapter 能表达 Provider 之间的差异，同时不直接写 Scheduler 的 PostgreSQL 或 AgentData 表。

## 接入新的 Provider

Portal 的通用部分只通过 Provider 声明和它的能力认识一个 Provider，不按名称分支。接入一个新的 agent Provider 需要的全部内容是下表各项；OpenCode 就是只提供这些内容接入的：

| 内容 | 位置 | 说明 |
|---|---|---|
| 声明 | `provider_catalog.AGENT_PROVIDERS` 中的一条 `AgentProvider` | 名称、显示名、操作、运行设置、媒体、运行中输入、启动指令的交付方式、Harness 能力（decision_5c62deb8253a）、新 Resident 是否默认允许子 agent、上游服务（`upstream`）、会话是否固定启动时的 Portal 工具（`session_tools_fixed`）、Portal 系统指令所在的位置（`system_instructions_place`）、凭据与会话存储的位置（`credential_globs`，测试框架的隔离组据此遮蔽）、自己发起的轮次怎样计入用量（`self_started_usage`）、运行时怎样安装更新（`runtime_updater`，[Provider 运行时的安装、依赖更新与 Codex App Server 部署](runtime-installation.md)） |
| Adapter | `adapter` 指向的类 | 走原生 agent socket 的 Provider 继承 `NativeSocketBackend`，只需给出 `provider_id` 和客户端；这一轮的运行、Portal 工具、运行中输入、交接、错误续跑和“允许开启 sub agent”开关都由基类按声明处理。需要更多时覆盖对应钩子（`turn_options`、`compaction_options`、`observe_turn_usage`、`prepare_native_session` 等） |
| 路由目录 | `catalog_module` 的 `routes()` 与 `catalog(route)` | 有了它，通用账号适配器 `ConfiguredAccounts` 就为每条路由生成执行账号；模型实时列出的 Provider 改用自己的账号适配器（`account_adapter`），Society 工作台和 HATG 面板在选中账号时通过通用接口 `/api/agent-workbench/agent-runtime-catalog?account_id=…` 读取它的目录 |
| 运行选项适配器 | `options_adapter`，默认 `NativeOptions` | 有原生权限预设或特殊运行参数时提供 |
| 上游 | `provider_egress.UPSTREAMS` | 登记上游的探测地址；未登记的上游不会让恢复等待（视为可达） |
| 契约测试 | `tests/core/execution/capability_contracts.py` 的 `ADAPTER_TESTS` 与 `WITHHELD` | 声明的每项能力都要登记这个 Provider 的 Adapter 测试，否则目录测试失败。有几项测试要求所有 Provider 都具备某种能力（运行中输入、错误续跑、`compact` 操作、交接保留这一轮）；Provider 的 Design 有意不提供其中某项时，在 `WITHHELD` 写明 Design 和原因（例如 Antigravity，[Antigravity Provider 的 ACP 会话与订阅账号接入](antigravity.md)），测试接受“声明了”或“登记为不提供”，两者不能同时成立 |

Adapter 还要遵守三条由通用部分读取的约定：

- **压缩要留下记录。** 声明了 `compact` 操作的 Provider，每次压缩（`/compact` 或 Provider 自己在上下文将满时压缩）都要在 `record_provider_compaction` 中调用 `record_native_compaction`，写明摘要、压缩时间和保留历史的起点。没有记录的压缩执行会被 Lineage 拒绝（“Compact execution produced no canonical Segment”）。`tests/core/execution/test_native_compaction.py` 检查每种会话型 Provider 都声明 `compact`（`WITHHELD` 登记为不提供的除外），并检查 Claude Code 与 DSH 的 Adapter 压缩后调用这个钩子。
- **文件工具用统一的参数名上报。** 本轮修改的 diff 和工具卡片按固定名称读取工具调用：`edit` 带 `file_path`（或 `path`）、`old_string`、`new_string`、`replace_all`，`write` 带 `file_path`（或 `path`）、`content`、`mode`（`management_common/provider/turn_artifacts.py`）。原生名称不同时由 Adapter 改名，例如 OpenCode 的 `filePath`、`oldString`。
- **执行账号名是 `<provider>_<route>`。** 路由名会出现在账号列表里，应当在拼接后仍然好读，例如 OpenCode 的示例路由 `alpha` 得到账号 `opencode_alpha`。

通用部分还提供 Adapter 直接使用的辅助函数，新 Provider 不需要自己再写一遍：自己启动本地 agent 进程的 Adapter 用 `resident_shell_environment.resident_process_environment` 得到进程环境（校验 Resident 身份，按授权加入 Portal 数据库地址），这个环境只交给进程，不写入任何文件；`ProviderRuntime` 子类用 `provider_updates` 的 `run_command`、`npm_version`、`pypi_version` 和 `linked_version`；压缩记录的替换历史用 `native_session_compaction.summary_history`。

声明和 Adapter 的发布方式不同：`management_portal/execution/providers/catalog.py` 位于共享源码（`management_portal/execution`），Dev 与 Release 的服务池以及 Release Web 都从 Dev 树加载它；Adapter、路由目录和运行时模块位于各实例自己的树中，Release 要等发布后才有。新 Provider 的声明和它的模块应在同一次发布中上线。在此之前，通用账号适配器 `ConfiguredAccounts` 读不到这个 Provider 的路由目录时只让它不提供账号，其余 Provider 的账号照常可用。

`tests/features/test_framework/test_provider_extension.py` 在新进程中只声明一个 Portal 不使用的 Provider（`tests/core/execution/hypothetical_provider.py`，一个 Qwen Code 式 agent）并检查通用部分都由声明接管：执行请求校验、账号与运行目录、Resident 注册与能力投影、Harness 规划、斜杠命令、提示词位置、会话工具、网络检查、运行时更新、ISA 参数、测试隔离和一轮对话。只提供模型接口的服务（例如 Groq、DashScope 上的 Qwen）不需要新的 agent Provider：它们登记在 LLM API Registry 中，作为 Model API Resident（`provider_api`）或一次性生成使用（[LLM API Registry 与直连 Model API Backend](../accounts/model-api-registry.md)）。

### OpenCode 的接入方式

OpenCode 以本地 HTTP 服务（`opencode serve`）提供会话、事件流（SSE）和中断接口。`management_portal/execution/providers/opencode_bridge.py` 是每个 Provider 会话一个的桥接进程：它启动并独占一个 `opencode serve`，在 Portal 的原生 agent socket 协议（`tfi.native-agent`）上提供一轮对话、运行中输入、中断、压缩、用量读取和释放，并把 OpenCode 的事件翻译成通用的工具与子 agent 事件。Portal 工具通过桥接进程内的 MCP 服务提供给 OpenCode（OpenCode 给它们加上 `portal_` 前缀，桥接进程上报时去掉）。OpenCode 自己的权限询问一律允许，向用户提问一律拒绝，权限由 Portal 的执行请求决定。OpenCode 使用运行时自己的配置目录（`XDG_CONFIG_HOME` 指向运行时下的 `config`），数据和状态目录放在会话目录中，主机用户自己的 OpenCode 规则、agent 和插件不会进入 Portal 会话；会话目录（provider-state 区域的 `opencode/`）对测试框架的隔离组遮蔽。

OpenCode 的 `system` 字段只作用于它所在的那条消息，所以声明为每轮都交付 Portal 系统指令；运行中追加的输入也带上这一轮的模型、系统指令和子 agent 开关，因为 OpenCode 从最新的一条用户消息读取它们。运行时由 `OpenCodeRuntime` 安装为代码目录 `dependencies/` 下的 `opencode-<版本>`，安装时把当时免费的模型写入 `models.json`；路由目录只提供这些模型。免费模型不需要账号；免费路由也没有计费账号（目录的 `provider_profile` 为空，执行账号没有 `billing_account_id`），所以 Home 账号面板不为它显示余额，调度也不对它启用额度保护。OpenCode Zen 说明免费期间可能使用请求数据改进模型，并且免费模型的上游会限流（HTTP 429 “Endpoint is unavailable”），失败后由通用的错误续跑重试一次。

OpenCode 也能连接其他模型服务。`opencode_provider_catalog.SERVICES` 列出的服务（目前只有 OpenRouter）各有一条路由，路由名就是服务名：OpenRouter 的路由是 `openrouter`。其他 `api_profile` 执行账号绑定一个支持 Chat Completions 的模型 API，这个 API 在会话中成为 OpenCode 的 OpenAI 兼容服务 `portal-<路由>`，也是该会话唯一的服务，可选模型是 API 登记的模型。服务路由使用 LLM API Registry 中显式绑定到这条路由的条目（模型 API 的 `routes` 绑定）：密钥和登记的模型来自这个条目，用量计入这个条目的余额（账号的 `billing_account_id`）。安装运行时会用一个占位密钥让 `opencode models openrouter --verbose` 列出全部模型，只保留能调用工具的模型写入 `models.json` 的 `openrouter` 项；路由目录把条目登记的默认模型和启用模型排在前面，默认模型沿用条目的 `default_model`，其余按名称排序。路由的上游服务是 `openrouter`，出口按这个上游判断。密钥从这个条目的 `api_key_file` 读取，随桥接进程的环境变量 `PORTAL_OPENCODE_API_KEY` 传入；桥接进程把它从 OpenCode 的环境中去掉，在 `opencode serve` 启动后、任何其他请求之前调用 `PUT /auth/openrouter` 交给 OpenCode（OpenCode 只在第一次请求时加载已配置凭证的服务）。OpenCode 把它写进会话目录下的 `data/opencode/auth.json`（权限 0600）；`launch.json` 和 OpenCode 的进程环境都不含密钥，Resident 在 bash 中看不到它。OpenRouter 按 token 计费，Portal 的用量记录只记 token 数。

OpenCode 的子 agent 在子会话中运行（`task` 调用的 `metadata.sessionId`）。桥接进程读取一轮的用量时，沿这一轮 `task` 调用找到子会话（以及子会话再派生的子会话），把其中的请求一并计入这一轮的用量，标为不在这一轮上下文中；子 agent 卡片随子会话每一步更新它累计的 token。运行中卡片的“停止”经桥接 `subagent/stop` abort 这次 `task` 调用的子会话（子会话还没建立时，建立后立即 abort），`task` 调用以中止失败返回，模型继续这一轮；桥接先发 `subagent/stopping`，卡片以已停止结束。

## 运行目录与能力描述

ExecutionService 可以为某个执行账号返回运行目录 `tfi.agent-runtime-catalog`：这个账号可用的模型、每个模型的推理强度与默认值、服务等级和输入类型，以及 `tfi.runtime-capabilities` 能力描述。能力描述声明 `settings`（可调的运行设置）、`operations`、`permission_presets`、`permission_labels`、`default_permission_label` 和 `harness_features`。Codex 订阅账号的模型列表在选中账号时从它的 App Server 读取（`model/list`，隐藏的模型不列出，缓存 60 秒），Codex API 密钥账号使用所绑定模型 API 登记的模型；其他 Provider 使用本地声明的目录。目录不包含认证文件和账号路径；读取失败时不会用另一个账号的目录代替。

| Provider | 权限预设 | 默认标签 |
|---|---|---|
| Codex | `default`（Ask）、`auto-review`、`full-access` | Full Access |
| Claude Code | `default`（Restricted）、`full-access` | Full Access |
| Kimi Code | `default`（Manual）、`full-access` | Full Access |
| DeepSeek Harness | 无 | 无 |

- **每个 Provider 的运行选项适配器是它能力描述和原生权限映射的唯一来源。** Resident 修改设置时，用同一个适配器校验字段、权限预设和账号可用的模型；不支持的请求在进入原生执行前失败。
- **Chat 页面按能力描述显示设置和操作。** 没有服务等级可选时不显示 Speed。Provider 名称只用于选择 Adapter 和诊断，Resident 和 Chat 不根据它判断功能。新增一个 Provider 的同类能力时，修改这个 Provider 的声明与映射，上层不增加按 Provider 名称的分支。
- **声明了 `full-access` 就表示用户可以选择这个原生运行预设。** Portal 把所选原生权限模式传给 Adapter；Resident 的文件系统范围和资源授权不随预设改变，资源授权由权限系统按 Resident 自己的权限判定（decision_b820faf42218）。

### 默认原生权限模式

Resident 未显式选择权限预设时，使用所选 Provider 支持的最开放原生模式：Codex 使用 Full Access（`danger-full-access`、审批策略 `never`），Claude Code 的原生订阅与兼容 API 路由使用 `bypassPermissions`，Kimi Code 使用 `yolo`。新建时的初始化、已有设置中未指定或清空预设的解析、运行目录中的默认标签和实际原生调用必须遵循同一份 Provider 声明。Portal 的 Claude 客户端未收到原生模式时也从该声明解析默认值，并在发送给独立部署的 daemon 前明确填写请求参数。

预设 ID `default` 表示用户显式选择的 Ask、Restricted 或 Manual；它与空值“恢复系统默认”含义不同。显式预设继续优先，Fork 沿用来源的显式选择。默认原生模式不修改 Portal 的资源授权、身份、工具可用范围或显式封闭目录约束。DSH 未提供可选的原生权限预设；一次性 API 不执行本地工具，两者不制造 Full Access 开关。

### Runtime Settings 的有效默认值

模型与推理强度未显式指定时，由运行选项解析器结合 Portal 默认设置和所选账号的模型能力决定实际参数。Codex 账号适配器在返回公共运行目录前使用同一个解析器，生成有效默认模型、默认推理强度，以及每个模型在未指定推理强度时的实际默认值。通用运行目录接口、模型选择器和执行提交共同使用这份结果；Society 工作台和 HATG 面板也按所选账号读取通用接口。

Runtime Settings 的默认选项文字、聊天状态栏和保存校验必须展示、接受同一个有效值。Provider 模型目录中的推荐默认值仅参与能力约束下的解析，不能直接替代 Portal 实际使用的默认值。模型不支持 Portal 默认推理强度时，界面显示解析后支持的值；模型不支持推理强度时，不显示其他模型的推理强度。空选项表示恢复默认解析，不构成显式指定一个模型不支持的参数。已有的显式模型和推理强度继续优先，显式指定不支持的值仍报错。

## 提示词与系统上下文

用户提示词、输入图片和系统指令由请求协议校验（decision_6ad0384e020d）。系统指令有两种附加策略：`session_start` 只在新会话或还没附加过时发送，`every_turn` 每一轮都发送。是否附加由 Runtime 决定，Adapter 只按调用说明发送最终文本。

Harness 可以为本轮加入上下文和工具。Adapter 把 Provider 实际可用的 Harness 工具名放进结果，SessionManager 在完成时并入会话记录；工具能力随会话保留。Codex、Claude Code、Kimi Code、DeepSeek Harness、OpenCode 和 Antigravity 都声明了 Portal 工具能力。

### 启动指令怎样交给模型

Resident 的启动指令（初始说明）由 Resident 业务层提供内容，每个模型 Provider 声明以下两种交付方式之一。交付方式区分启动说明在模型请求中的位置，不表示每轮都重发；发送时机仍由统一附加策略控制：

| 交付方式 | Provider | 含义 |
|---|---|---|
| `user_prompt` | Codex、DeepSeek Harness | 放进用户提示词 |
| `system_instructions` | Claude Code、Kimi Code、OpenCode、Antigravity、独立模型接口 | 作为结构化系统指令交付 |

SocietyService 中的 Resident 执行桥接组件读取这个声明，决定本次是否把启动指令并入提示词；Runtime 按附加策略决定是否发送，Adapter 完成实际交付。Provider 之间的差异因此集中在交付这一处，Resident 业务代码沿用同一套启动流程。

## 事件与运行中输入

ExecutionService 在提交 Worker 事件的同一事务中更新执行视图。PostgreSQL 的 execution_activity_cards 按执行和位置逐卡保存，更新时只读身份、顺序和置顶标记，只写变化的卡片、删除离窗卡片。每次执行只保留最近 14 条活动和仍在运行的计划、子 Agent 卡片。同一卡片的新状态替换旧状态。活动变化会更新执行时间，其他进程的等待者也能发现变化。Chat Workspace 从会话快照读取最近活动，Agent Trace 保存正式工作历史。

运行中的恢复点和完成结果由同一次执行尝试串行保存。完成后只补充待提交的绑定信息，迟到的进度不能覆盖完成记录。接管沿用实际注入时间，恢复压缩只查当前 Agent 和执行已保存的片段。

已完成的对话消息按执行 ID 和消息 ID 去重，写入 execution_pending_outputs，独立于活动窗口。Resident 按顺序接收，提交到会话后只确认已处理的消息。投递失败或服务重启时可重读待投递消息。执行终态确认时释放临时视图和剩余投递数据。

Provider 的流式事件先由 Adapter 翻译为 Portal 的规范事件，再经回调环境交给 Worker 和 Scheduler。活动摘要会压缩并脱敏：token 增量和原样的用户消息不作为普通活动文本透出，单段活动文本最多 16,000 字符；模型文本、工具调用和工具结果使用规范事件类型。

这条事件流用于观察进度。需要长期保存的输入、输出、工具和压缩内容，由 AgentData 投影器同时写成规范记录；Adapter 事件不能代替 AgentData。

主会话中，Claude Code、Kimi Code、DeepSeek Harness 和 OpenCode 分别从 `TodoWrite`、`TodoList`、`todo_write` 和 `todowrite` 提取进入 `in_progress` 的步骤标题。Claude Code 还读取 `TaskUpdate` 携带的进行中描述或标题。Claude Code、Kimi Code 和 OpenCode 从原生 Bash 工具的 `description` 读取工作摘要。Adapter 将这些文字作为 `commentary` 交付，保留原工具活动和最终回答。同一次调用只提取一次，未变化的进行中步骤和连续相同的文字不重复发送。命令、结果、内部推理、子会话和外部工具内容不参与提取。

运行中追加输入和本轮设置更新先由 Scheduler 持久保存。Adapter 通过回调领取，发给 Provider，再报告投递成功或失败。各 Provider 的持续会话 `turn` 按声明的能力接收追加输入。本轮设置更新只有 Codex 支持，其他 Adapter 报告投递失败。

- **Codex** 用 App Server 的 `turn/steer`（[共享 Codex App Server 的会话与 turn 协议](codex-app-server.md)）。
- **Antigravity** 启用会话控制后，通过账号服务的 `portal/steer` 顺序发送，独立等待各条输入的回执。原生请求的结束与整个轮次的结束可能不同步，详见[Antigravity 的会话与输入交付](antigravity.md#会话与输入交付)。
- **Claude Code、Kimi Code、DSH、OpenCode** 的一轮是一个阻塞调用。调用期间，`TurnInputPump`（`management_portal/execution/turn_input_pump.py`）每 0.25 秒依次领取 Scheduler 的运行中输入和 Agent Harness 循环治理的提醒，交给 Adapter 的投递函数：Claude Code 是 daemon 的 `turn/steer`（[Claude Code Provider daemon 与 Session 接入](claude-code.md)），DSH 是桥接插件的 `turn/steer`（[DeepSeek Harness Provider 的会话接入](deepseek-harness.md)），Kimi Code 是把输入排成新提示后并入正在运行的提示（[Kimi Code Provider 的 Session 接入](kimi-code.md)）。Provider 在当前一步结束后读到这段输入，这一轮的回答包括对它的回应。
- **投递失败时不丢输入。** 追加输入只接受文字。图片、用户提问的回答、本轮设置更新、预期轮次不匹配或 Provider 已在收尾时，报告投递失败。追加输入随后按 Resident 规则改为下一轮处理，循环治理提醒记为未发送。Worker 接回原 turn 后可以继续接收受该 Provider 支持的追加输入。

### 模型消息的条目身份

一个 Provider 轮次归属一次执行。适配器在每个 Agent 的轮次内为每条定稿的模型消息发出一次 `item/completed`。过程说明和收尾回复使用相同的身份规则。子 Agent 通过 `subagent/event` 的 `traceKey` 标明归属；公共记录层加入执行和子 trace 的作用域。适配层以上只比较条目 ID 是否相等。

- 优先使用 Provider 的原生消息 ID。一条原生消息含多个文字块时，加上块在原消息中的序号。
- 缺少原生身份时，可用持有轮次的进程从轮次开始维护的序号。观察者交接时必须能重放原事件或接续原位置。无法保证时，适配器留空，由公共层按轮次 ID 和定稿正文补齐。随机值、固定占位值和续跑次数都不能标识条目。
- 实时接收、重连接管和持久记录恢复必须给同一条消息相同的 ID 和正文。若两种来源无法对应，适配器选定一个定稿来源，或在切换时继承已发事件。Worker 接回原轮次后复用已有记录。执行结束时复述已发文字不会产生新条目。
- 流式预览沿用定稿条目的 ID。提前取得不了 ID 时，可省略该预览，或在完成事件中标明它结束的预览 ID，让活动投影替换对应行。

### 实时上下文用量

声明 `context_usage_events` 的 Provider 在运行期间发送 `thread/tokenUsage/updated`。`tokenUsage.context` 是主会话当前上下文样本，`modelContextWindow` 是该模型的有效窗口；它们同时进入执行状态与 Harness 的事件观察入口。Harness 按这项能力和实测比例决定提醒，不按 Provider 名称分支。整轮累计用量仍用于结算，子 Agent 用量仍归属其自己的会话，两者都不能替代主会话上下文占用。

| Provider | 当前上下文与窗口来源 |
| --- | --- |
| Codex | App Server 原生 token 通知中的当前请求与窗口 |
| Claude | 每次主会话 AssistantMessage 后读取 SDK `get_context_usage` 的 `totalTokens` 与 `maxTokens` |
| Kimi | 主会话 `turn.step.completed.usage` 的输入及缓存读写；窗口来自所选模型配置的 `max_context_size` |
| DSH | 主会话 `assistant/message.usage` 的输入及缓存读写；窗口来自 `request/context.contextWindow` |
| OpenCode | 主会话 `message.updated.tokens` 的输入及缓存读写；窗口来自模型目录的 `limit.context` |
| Antigravity | ACP `usage_update.used` 与 `size`；不以整轮累计 token 代替上下文样本 |

用量或窗口暂缺时不推算百分比，也不阻止本轮继续。Claude 的读取有短超时；下一次主会话消息可再次提供样本。一次性模型接口没有持续的原生 Agent 轮次，不声明这项实时能力。

## 取消和中断

取消分三层：Scheduler 记录取消意图，Worker 把意图交给 Runtime，Adapter 对已登记的中断目标尝试中断。Provider 还没有分配中断目标时，Runtime 的前置检查可以阻止调用；Provider 返回后 Runtime 再检查一次，已经取消的执行不会被提交成成功。

中断只保证“尝试”。Provider 拒绝中断或连接中断时，Scheduler 仍然通过租约、终态提交和维护流程确定这次执行的最终状态，并保留原因；Adapter 不自行修改 Scheduler 状态。

### 计划内中断

计划内 Worker 交接、用户取消、Provider 故障和失去领取资格分别保留各自原因。旧 Worker 完成持久准备后解除跟随并释放领取资格，新 Worker 恢复观察同一原生轮次。Runtime 保留原执行与恢复点，不把计划交接提交为失败或取消。

Provider 目录的 `handover_keeps_turn` 声明适用于所有 turn Provider：旧 Worker 离开这一轮，新 Worker 以原 turn ID 接回。计划交接不发送新输入，也不消耗故障预算。真实中断和 Provider 故障进入错误恢复策略；为恢复发送的续接输入以 `recovery_input_sent` 记录。身份与 Goal 的处理见 [共享 Codex App Server 的会话与 turn 协议](codex-app-server.md)，持久准备与释放见 decision_075f66430606。

## 恢复点与故障恢复

Provider 成功返回后，Runtime 先保存“Provider 已完成”恢复点，其中包含规范结果和 Provider 恢复信息。之后即使 AgentData 或会话对应关系的提交失败，下一次恢复也能跳过第二次 Provider 调用，只补完内容记录和会话提交。

故障发生在“Provider 是否已经完成还不清楚”的时间窗里时，能否安全重试取决于 Adapter 提供的恢复能力。统一契约不保证所有 Provider 都恰好执行一次，也不允许在缺少证据时把可能重复的动作描述成已恢复。

路由需要调整时，Adapter 通过回调请求改换，由执行层更新容量和路由记录；Adapter 不直接修改会话对应关系。新增 Provider 因此主要改动适配层，Scheduler 不需要理解新的原生协议。

## Codex 的连续无进展恢复预算

一次执行可以包含多轮 Provider 调用和多次 Worker 领取。Codex Adapter 在观察到故障后，可能为继续同一次执行而再次调用 Provider，这称为一次**恢复尝试**。**连续无进展预算**限制两次有效工作进展之间最多可以有几次恢复尝试。有效工作进展指模型或工具确实重新产生了结果；任务是否完成仍由原来的终态流程判断。

### 预算的范围和耗尽结果

- **每次执行最多允许 3 次连续无进展的恢复尝试。** 首次正常请求不计入。首次请求和之后 3 次恢复都没有产生有效进展时，第四次故障使这次执行失败。
- **恢复路径共用计数。** Provider 系统错误、已进入恢复策略的中断和容量错误、已接受的一轮断线重连共用无进展恢复预算。错误能否续跑由恢复策略判断，直接终止的错误不会被预算机制改为重试。
- **安排恢复前先扣一次预算并保存。** 同一次故障从快速续跑转到通用续跑，只扣一次。一次断线后的 socket 重连在 180 秒内退避等待，期间不重复扣减；期限结束仍不可用时，保存原 turn ID 后延迟重新领取。
- **重新领取不重置已用次数。** 重新排队、更换或重建 Worker、恢复恢复点、开始新的 Provider 轮次，都保留已经用掉的次数。Worker 的领取次数只描述调度，不作为预算依据。
- **计划交接不算故障。** 只恢复观察原 turn，不扣预算、不消耗快速续跑次数，也不重置已用预算；交接后的真实 Provider 故障照常计入。
- **耗尽后明确失败。** 第 3 次恢复仍然失败且没有新进展时，Adapter 抛出 `provider_recovery_exhausted`，错误详情包含 `provider: codex` 和 `max_recovery_attempts: 3`；Worker 提交 `failed`，这次执行之后不再作为恢复任务被领取。
- **业务重试与技术恢复分开。** 技术恢复由 Harness、Runtime 与 Adapter 在同一次执行内完成，受上面的预算约束。执行失败后由用户明确要求继续、或由 Lineage 流程决定的重试，属于新的业务输入；SocietyService 不会自动生成 `continue` 来绕过已经耗尽的预算。恢复策略的归属见 decision_5c62deb8253a。

### 什么算有效进展

Adapter 只从当前轮次的 `item/completed` 事件判断有效进展：

- 事件必须有非空的 `item.id` 和 `turnId`，并且 `turnId` 等于当前已接收的轮次；带有错误或状态为 `failed`、`cancelled`、`interrupted` 的结果不算。
- **完成的模型消息算进展：** `agentMessage` 的文本不是空白。还在流式输出的片段不算。
- **成功的工具结果算进展：** `commandExecution`、`fileChange`、`mcpToolCall`、`dynamicToolCall` 和 `imageGeneration` 的状态为 `completed`；`webSearch`、`imageView` 按已完成事件判断，协议没有 status 字段。工具退出码缺失或为 0，`success` 不为假，嵌套的 `result.isError` 不为真。
- **控制类活动不算进展：** 开始、心跳、状态变化、重连提示、推理片段、压缩完成、空输出和失败的工具结果。压缩成功只表示上下文整理完成，不代表模型重新做了用户的工作。
- **重放的旧事件不会重复生效。** Adapter 记住当前轮次已经见过的结果 ID；恢复同一轮时沿用这些 ID。接收新的一轮时换一个新的记录集合，但保留预算。
- **出现有效进展后，连续无进展计数和快速续跑的局部次数都清零。** 其他控制切换次数的限制保持不变。

### 等待、取消与保存

- **正常等待不扣预算。** Provider 明确报告压缩仍在进行，或 thread 正被另一个写入方占用时，原来的延迟重新排队继续有效；真正抛出的压缩失败或等待失败才计入故障。
- **用户取消立即生效。** Adapter 在恢复路径中检查取消；运行中控制等待或压缩时收到中断，就把取消传回执行层，不再安排恢复。
- **预算通过统一回调保存。** Adapter 调用 `set_provider_recovery_state` 提交状态，由 Runtime 和 Scheduler 持久保存并交给下一次调用。
- **保存的数据很少。** `checkpoint.provider_recovery_state.recovery_budget` 只包含 `attempts`（已扣的次数）、`turn_id`（当前接收的轮次）和 `completed_item_ids`（这一轮已见的有效结果 ID），不保存提示词、模型正文或工具结果。
- **清理临时恢复阶段时保留预算。** 健康工作期间只在内存中累计结果 ID，不为每个成功的工具结果额外保存；扣预算和清零时保存包含已见 ID 的快照。

`management_portal/execution/providers/codex/recovery.py` 实现预算、进展判定和重放去重，`management_portal/execution/providers/codex/turn_run.py` 在恢复路径中调用它。Codex 的错误续接使用公共 `provider_error_continuation` 处理等待、次数、取消和事件，再保存本次执行的恢复状态。定向测试验证重新领取后预算仍有效、真实进展清零、重放事件不清零、断线重连和取消；外部 Provider 使用测试替身。

## Claude Code 的工具与账号

Claude Adapter 使用 SessionManager 已经解析的路由；它与运行选项中的 profile 冲突时拒绝执行。成功的 `turn` 或 `fork` 把实际路由放进结果，由 SessionManager 提交。原生订阅与 DeepSeek 兼容 profile 的认证选择属于 Claude Code daemon 和它的 profile 目录，不进入 Scheduler 或 AgentData。

Claude 可用的 Harness 工具通过 SDK 的 MCP 接口和 Unix socket 回调到 Worker；工具的处理函数、取消检查、授权和结果后处理都留在 Worker 中。本轮工具目录和 Resident 身份由 Adapter 传给 daemon。这条工具通道不用于交互审批或运行中追加输入；完整协议见 [Claude Code Provider daemon 与 Session 接入](claude-code.md)。

- **输入图片按路由能力交付。** 请求带图片时，Adapter 检查所选 profile 的目录是否声明支持图片；支持时把图片随本轮交给 daemon，不支持时这次执行失败。
- **Claude Code 自己完成的上下文压缩会被记录下来。** Claude Code 在它的进程内压缩上下文。每一轮结束后，Adapter 读取这个会话的 transcript，发现 AgentData 还没有记录的最新一次压缩时，通过 `record_compaction` 把它记为 Provider 上下文的起点，压缩后原样保留的消息排在它之后。之后从某条消息 Fork 或重启时，就能从这次压缩开始带入上下文。读取失败只记日志，不影响已经完成的这一轮。

## 本地模型请求计时

Adapter 可以在完成事件的 `params.request_timing` 中传递已有的 `started_at` 和 `finished_at`；直连模型 API 在 `provider_output.request_timing` 中传递相同字段。时间采用带时区的 UTC 表示。`started_at` 必须来自本地实际发送这一次模型请求的边界；`finished_at` 优先采用响应收完或原生运行时明确报告请求完成的时间。原生事件只有 Segment 完成观察时可以保存该完成时间，但不能与缺失或不同层级的开始时间组合成请求耗时。turn/step 开始、消息创建、首字时间和 Execution 总跨度都不能替代请求发送时间；未观测到的开始时间留空。

模型传输与时间观察的边界遵循 decision_25eb93d803a4 的“模型请求时间观察”。Portal 直接调用的模型 API 在现有传输边界复制时间；DSH 在 Portal 自己拥有的 `fetch` 边界复制会话身份与时间，原调用参数和返回值保持不变。原生 Provider 只有已有事件明确提供请求边界时才能填写请求时间。当前 Codex、Claude Code、Kimi 和 OpenCode 适配器没有可靠 dispatch 观察的模型段，其 `started_at` 保持为空；原生会话、轮次或输出身份可读，不意味着该身份同时具有发送时刻。

观察仅复制已有的必要时间字段，不转发模型请求，不改变 base URL、认证、代理环境、TLS、压缩、重试或 HTTP/WebSocket 方式，不通过读取响应正文提取关联身份，也不在响应回调中同步查询计时服务。时间副本按实际生成该输出的请求和原生身份关联；重试、主会话与子会话分别归属，缺少唯一关联时保持未知。

观察回调异常、设置不可读、现场时间缺失或关联不确定时，放弃相应时间副本，继续保留模型输出和原来的执行结果，不追加模型重试。历史事件重放不补造发送时刻，也不为了取证改写模型 Segment。可得的请求区间包含网络与远端排队，不能称为纯 Provider 计算时长；同一响应产生的多个 Segment 区间可能重叠，不能相加作为整轮耗时。

ExecutionService 没有模型计时代理，四类原生 Adapter 不生成本地代理地址，不安装计时插件或附加计时请求头。确认一条路线能提供哪些时间，需要实际会话绑定、已加载实现及原生观察事实，不为补时间中断会话、改路由或重发业务。

## 请求计时开关

Portal System Lineage 的 `system:request-timing:enabled` Event 拥有全系统模型请求时间记录开关，默认开启；ExecutionService 的 `request_timing` 读取其本地持久投影。`GetExecutionSettings.model_request_timing_enabled` 返回该投影；`UpdateExecutionSettings` 由 Lineage owner 转为同一 Event 的暂停或恢复。读取和修改仍检查当前调用者的管理员权限，不能借用会话 owner 或历史请求的主体。管理界面是入口，不另保存用户级状态。

关闭只停止后续持久化的可选请求时间副本，不删除已有 Segment 时间，不改变原生完成事件、模型传输、会话路由或容量。设置是否可读、时间记录是否开启与某个原生 Provider 是否提供 dispatch 事件是不同事实。开关投影沿用 `provider_timing_proxy_enabled` 这个物理列名，列名不表示存在代理传输。

格式名与版本须精确匹配当前规范值，校验规则见 decision_86aed2f0e8c7；本篇同时校验各字段和结构版本，不接受历史前缀或其他版本。

## 显式原生执行期限

账号接入的 OpenCode 真实 Check 为原生生成轮次提供 90 秒期限。普通业务未显式提供期限时沿用原有行为。Adapter 将期限送入原生桥，恢复同一原生轮次时从其持久开始时间扣减已用预算，不因 Worker 换代重新计时。

到期先请求该原生会话 abort，并有界核对其 idle 状态。已确认 idle 的失败保留 provider_turn_deadline；尚未确认保留 provider_turn_cancel_pending。通用 Harness 错误恢复把两种明确控制边界直接提交给原执行收尾，不发送 continue、不更换模型或账号。账号 Check 将前者展示为超时，不凭空生成 HTTP 状态。

原生控制观察仅公开 busy/idle/retry、重试计数、下一重试时间、事件种类计数和明确取得的 HTTP 状态、可重试布尔值、数字 retry-after。故障文字仅投影为固定原因类别，不复制原生消息、URL、凭据、响应头集合或正文。取消前后的原生状态与失败事实一起保存；Portal 接入完成、原生重试等待与上游生成成功分别判断。

免费原生 SDK 明确报告 free usage exceeded 等用量耗尽事实时，桥立即执行同一 abort 与 idle 核对，返回 provider_usage_limit，不等待数小时的原生退避。Check 展示服务商额度不足；未取得 HTTP 状态时保持未知，不把原生重试文本推断成某个状态码。
