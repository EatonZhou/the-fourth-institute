---
kb_id: decision_21c09c81ae3e
type: decision
project: AI员工
created_at: '2026-11-29'
version:
  number: 5
  created_at: "2026-11-29"
  created_by:
    user: ""
    agent: "resident_9edb49ed68fb"
  updated_at: "2026-11-29T05:49:11Z"
  updated_by:
    user: ""
    agent: "resident_9edb49ed68fb"
importance: 8
ai_generated: true
links:
  source: []
  related:
  - decision_68ec875f4384
  - decision_898b8911a2ff
  - decision_5c62deb8253a
  - decision_8b2fa224616b
  supersedes: []
  derived_from: []
---
# Tool 运行时：ToolService、函数名、结果格式、MCP 连接与发现快照、按需载入

本篇规定 `tool` 资源（decision_68ec875f4384）在运行时怎样工作：谁托管 MCP 连接，模型看到的函数叫什么，调用结果长什么样，连接怎样保持和恢复，能力列表怎样发现和保存，能力很多时怎样控制上下文成本。工具资源的身份、登记、目录页面和 Resident 选择见 decision_68ec875f4384，指令与工具的分界见 decision_898b8911a2ff，Harness 与 Provider 能力见 decision_5c62deb8253a。

参照对象：MCP 规范的 Tools 部分，官方 Python SDK（`mcp`），以及 DeepSeek Harness 的工具与 MCP 实现（带服务器名前缀的稳定函数名、长连接加重连、整代替换、只重发被拒绝的调用、按需载入）。

## 基本概念

- **ToolService**：与 ResourceService、ExecutionService、LineageService 并列的独立服务，组件名 `tool`。它托管所有 MCP 连接，是 `ProbeTool` 指令的 owner，负责 MCP 能力的发现、调用和快照刷新。它没有自己的数据库表，所有持久数据经 ResourceService 读写；连接、退避、在途调用都在内存里，服务重启后丢失。内置工具的操作仍由各自的 owner 执行，不经过 ToolService。
- **工具客户端**：各进程（Worker、Web、ToolService）共用的库，负责按工具键或工具 ID 解析并路由调用：`mount` 为 `mcp` 的能力交给 ToolService，内置操作交给原 owner；同时提供函数命名与结果规整。
- **工具名（`name`）**：工具在一个部署里唯一的短名称，由 `[A-Za-z0-9_-]` 组成，长度 1 到 32，不含连续两个下划线。内置工具的工具名是模块名；登记其他工具时由登记者给出。工具名只由本地登记决定，服务器自报的名字不参与命名。
- **函数名**：模型调用一项能力时使用的名字，格式为 `<工具名>__<能力名>`，例如 `telepus__GetTelepusStatus`、`github__create_issue`。`hatg_instruction` 的函数名保持 `hatg_instruction`。
- **发现快照**：一个工具当前已知的能力列表及其来源说明，保存在 ResourceService 里，所有进程共用。
- **连接**：ToolService 与一个 MCP 服务器之间保持的会话，按（调用方，工具）各持有一条；调用方是 Resident 或 User。
- **装配**：每轮对话开始前，Portal 依据 Resident 的工具选择，生成这一轮要挂载的函数和要送达的工具说明。

## 设计点

### 服务边界与接入

- ToolService 是共享服务：Dev 与 Release 共用一个 ToolService，和 resource、execution、society、worker 一样。它的本地 IPC 套接字为 `tool_service_socket()`（`runtime/s/tool-service.sock`，可由 `PORTAL_TOOL_SERVICE_SOCKET` 覆盖），请求带签名的调用方断言，沿用 `rpc_auth` 与本地 IPC 的互相认证。
- 启动顺序：在 resource 之后、worker 之前；停止顺序相反。它依赖 resource，不依赖 society。发布激活按 resource、execution、society、tool、worker 的顺序处理受影响的组件；它的停止方式见“MCP 连接”。调用方经 `connect_service` 连接它，重启等待时间由调用方指定（见“故障与降级”），不使用通用的 30 秒。
- ToolService 只导入 `management_common`、HATG 内核与路由、资源服务客户端、SDK，不导入任何功能包，也不导入内置工具的处理代码，这样功能代码的改动不会使发布重启它（发布按服务已导入的模块决定是否重启）。
- 指令 owner 增加 `tool`：`owner_socket("tool")` 解析到 ToolService 的指令套接字，`ProbeTool` 由 ToolService 的指令内核执行。

### 函数名

- 函数名由工具名、两个下划线和能力名拼成，字符限于 `[A-Za-z0-9_-]`，总长不超过 51 个字符。各 Provider 的完整函数名不超过 64 个字符；Claude 与 Kimi 的适配器把 Portal 工具挂在名为 `portal` 的 MCP 服务器下，函数名前被加上 `mcp__portal__`（13 个字符），其余 Provider 不加前缀，51 取最严的一个。工具名不含连续两个下划线，所以第一个 `__` 前永远是工具名，不同的（工具，能力）组合不会拼出相同的名字。
- 拼出的名字满足限制时原样使用。含有其他字符或超过长度时，非法字符改写为 `_`，名字主体截断到 38 个字符，再加 `_` 和 12 位十六进制校验码，整个名字不超过 51 个字符；校验码取 `(工具 ID, 原始能力名)` 的 SHA-256 前 12 位，因此同一能力每次得到同一个函数名，不同能力不会撞名。
- 向 MCP 服务器发送 `tools/call` 时只使用原始能力名，函数名不会回传给服务器，也不从函数名反推能力名。
- 修改工具名后，已有选择仍按工具 ID 和能力名解析，新的函数名从下一轮装配起生效。`tool_describe`、`tool_call` 不含 `__`，不会与任何能力函数重名。

### 协议层

- MCP 的握手、协议版本协商、请求与响应、取消、超时都交给官方 Python SDK（固定版本，列入运行依赖）。连接使用 SDK 的 `Client`，模式为 `auto`：先尝试新版的无状态握手，服务器不支持时回退到传统握手；Portal 的连接文档里没有协议版本字段，也不核对协议版本。
- **Streamable HTTP** 使用 SDK 的传输，配一个 `httpx2` 客户端：固定请求头来自连接文档（凭据引用解析后的值），不读取环境里的代理设置，单条消息上限 2 MiB。地址限制不变：HTTPS，或回环地址的 HTTP，地址中不带凭据与查询。
- **stdio** 使用 Portal 自己的传输：子进程由 Portal 进程运行时创建并拥有（`spawn_process`，随所有者退出而结束，由终止进程树的接口关闭），按 MCP 的 stdio 约定每行一条 JSON 消息，读写到 SDK 的消息流上。进程树的生命周期归 Portal 进程运行时管理，所以不使用 SDK 自带的 stdio 传输。子进程的工作目录是 ToolService 运行目录下按工具划分的私有目录；连接文档可以给出可选的 `cwd`（绝对路径）。
- 服务器发来的 roots、sampling、elicitation 请求不支持，按 SDK 的默认行为回复错误。
- OAuth 授权流程暂不接入：连接文档只使用凭据引用；需要 OAuth 的服务器暂不能登记。资源（resources）与提示模板（prompts）不接入，服务器通过资源链接返回的地址以名称与地址的文字送达模型。

### 统一调用入口

- 页面和模型两个通道都经过工具客户端：先按工具键或工具 ID 和能力名解析，`mount` 为 `mcp` 的能力经 ToolService 的 `tool.call` 调用，内置操作交给原 owner。`tool.call` 的请求带工具 ID、能力名、`arguments`、调用方断言和提供给服务器的调用来源（Resident、Execution、工具调用 ID）；ToolService 用快照里的输入 schema 校验参数，在超时与取消的约束下执行，把结果规整成统一的结果格式。参数缺省或为 `null` 时按 `{}` 处理，不是对象则作为请求错误拒绝。
- 模型通道只挂载 Resident 选中的能力，调用本身不再检查“是否被选中”（decision_68ec875f4384）。按需载入的能力由 `tool_call` 在被选中的范围内解析，这是挂载范围，不是权限检查。
- `idempotency_key` 与 `expected_version` 只对内置工具的操作有意义，MCP 能力忽略它们。
- 默认单次调用超时 60 秒；MCP 连接文档里的 `timeout_seconds` 可以覆盖。**取消**靠调用方断开本地 IPC 连接：Worker 的 Turn 被停止时关闭连接，ToolService 感知后取消进行中的 MCP 请求，连接保持可用。
- **结果未知。**请求已经发出、响应因 ToolService 崩溃或重启而丢失时，作为执行错误“结果未知”返回，调用方不重发。
- 耗时更长的内置工具返回 `call_id` 和“处理中”，之后按 `call_id` 读取结果。

### 结果格式

- 调用结果采用 MCP 的形态：`content` 数组（文本、图片、音频、资源链接、嵌入资源）、可选的 `structuredContent`、`isError`；外加 Portal 的 `call_id` 与状态（`completed`、`processing`、`failed`）。内置工具的结果同样包装成这个形态：数据放进 `structuredContent`，同一份 JSON 序列化后放进一个文本块。
- **两层错误。**调用被拒绝的原因（工具或能力不存在、参数不符合 schema、能力未被提供、连接暂不可用、ToolService 不可用、连接数超限）作为请求错误返回，带稳定的错误码；调用已经执行但失败（服务器返回 `isError` 或 JSON-RPC 错误、超时、连接中断、结果未知）作为 `isError: true` 的结果返回，文字写明原因，让模型读得到、改得了。参数不符合 schema 的拒绝里附上该能力的输入 schema，模型可以据此直接改正。
- **送达模型的投影。**多个文本块以换行连接；`content` 为空时文字为“工具没有返回内容”；`isError` 且没有文本块时文字为“工具报告了错误，没有说明”；资源链接投影为名称与地址；音频、嵌入资源和未知类型的块投影为一句说明文字。
- **图片。**Provider 的 Adapter 声明 `tool_result_images` 能力时，图片原样送达，缺省视为不支持，改送一句说明图片被省略的文字。图片按整批校验：媒体类型限 `image/png`、`image/jpeg`、`image/gif`、`image/webp`，数据是合法的 base64，解码后每张不超过 5 MiB，一次结果最多 8 张，总量不超过 12 MiB；任何一项不合格，整批图片都改为说明文字。
- **交给 Harness 的形式。**Harness 工具的处理函数返回文本，或返回带图片的结果对象；工具客户端按本轮 Adapter 声明的能力决定返回哪一种，不支持图片时已经把图片换成了说明文字。Adapter 把结果交给 Provider 时转成各自协议的内容块。
- **体积。**一次响应序列化后不超过 16 MiB，超过时作为执行错误“结果过大”返回；结果超过 Harness 工具输出卸载的触发阈值（默认 64 KiB，由 Harness 设置决定）时，沿用 Harness 已有的结果卸载：模型得到预览和读取句柄，不由各个工具自行截断。
- **输出校验。**能力声明了 `outputSchema` 且 schema 有效时，`structuredContent` 按它校验，不符合时作为执行错误返回；`outputSchema` 无效或使用不支持的方言时忽略校验，结果照常返回。
- **凭据脱敏。**错误文字、调用结果和快照里出现本次已解析的凭据值时，该值替换为 `[redacted]`，调用照常返回。

### MCP 连接

- **持有。**连接由 ToolService 持有，ToolService 里有一个专用的事件循环，每条连接是这个循环里的一个持有任务（打开 SDK 客户端并等待关闭信号）；校验等耗时计算在循环之外的线程里完成。每个调用方的凭据只用于它自己的连接，不会被其他调用方复用。
- **作用域。**连接按（调用方，工具）持有，首次调用或探测时打开，由所有 Worker 共用：服务器的会话状态跨轮、跨 Worker 保留，空闲 10 分钟关闭。工具的 `mount` 或凭据变化、ToolService 停止或重启时，相关连接关闭，服务器状态随之丢失。
- **容量。**同时存活的 stdio 子进程不超过 64 个，每个调用方最多 8 条连接，单条连接上并发调用不超过 8 个。超限时先淘汰空闲最久的连接，没有空闲连接时以请求错误“连接数超限”拒绝。同一（调用方，工具）的并发打开合并为一次。
- **打开与发现的预算**固定为 30 秒，独立于调用超时。
- **只重发被拒绝的调用。**Streamable HTTP 的传统会话失效（SDK 抛出 `MCPError`，错误码 -32600，消息 `Session not found`，对应请求带着会话 ID 收到 HTTP 404）表示服务器在执行之前拒绝了这次请求：关闭这条连接，重新打开，把这次调用重发一次；重发又被拒绝时作为执行错误“会话失效”返回，不再重发。其他任何情况都不重发：错误码 -32000、消息 `Connection closed` 表示传输中断（stdio 进程退出，或 HTTP 连接断开），在途调用作为执行错误返回，因为它的效果可能已经发生；连接标记失效，下一次调用重新打开。请求超时是执行错误，连接保持。新版无状态握手没有会话，服务器重启后下一次调用直接成功。
- **退避。**连续打开失败时，间隔从 1 秒起每次加倍，最长 30 秒；退避期内的调用立即以“连接暂不可用，N 秒后重试”拒绝。失败计数只在一条连接持续存活 30 秒以上后才清零，所以反复“连上就崩”的服务器保持退避。
- **关闭。**先关闭子进程的 stdin，等待 2 秒，仍未退出则终止整棵进程树，再等待 2 秒；HTTP 连接发送会话终止并关闭客户端。新连接在旧连接关闭完成之后才启动，关闭本身有界。
- **停止。**ToolService 收到停止信号后不再接新调用，等待进行中的调用最多 20 秒，之后取消它们，关闭全部连接并终止进程树；子进程随所有者退出而结束，ToolService 异常崩溃时也不会留下孤儿进程。
- **凭据。**打开连接时解析凭据，并记录已解析值的 SHA-256 指纹（不保存明文）；每次调用前重新解析，指纹变化才关闭并重新打开，值没变的通知不影响连接。stdio 子进程的环境沿用连接文档的 `env_allowlist` 与凭据引用规则，其他主机变量不传给子进程。
- **通知。**传统会话里服务器推送的 `notifications/tools/list_changed` 经 SDK 的消息处理器到达，触发快照刷新；5 秒内的多次通知合并为一次刷新；处理器带着连接代号，已被替换的旧连接迟到的通知忽略。新版无状态握手没有推送，快照由 `ProbeTool` 或“服务器声称能力不存在”触发刷新。

### 发现快照

- 快照保存：能力列表（名称、标题、说明、输入 schema、可选的输出 schema 与提示 `annotations`、状态）、服务器返回的 `instructions`、发现时间、整体状态（`ok`、`failed`、`stale`、`never`）、失败原因，以及单调增加的 `revision`。内置工具的快照是代码声明，服务启动登记时写入，状态恒为 `ok`。
- **存放。**快照是 ResourceService 里的一个集合 `tool_snapshot`（和 `tool` 集合同在 `registry_documents` 表），每个工具一行，键为工具 ID，整份替换，不写审计，也不改变工具文档的版本。单份快照序列化后不超过 4 MiB。快照是可以重新探测得到的派生数据。
- **读取。**`ReadResource` 读取单个工具时返回快照；工具列表和搜索不带快照。装配按 `revision` 在进程内缓存，只在版本变化时重读。
- **写入。**只有 ToolService 和服务启动登记写快照，经 ResourceService 端口的“整份替换”方法完成；刷新读取完整的能力列表（分页读取，最多 32 页、1024 项）后在一次写入里替换，读取失败、列表里同一原始名称出现两次、超出数量或尺寸上限，都使这次刷新失败，保留上一份快照，只更新整体状态与失败原因。
- **逐项状态。**输入 schema 无效（含引用其他文档的 `$ref`）的能力标记为 `unusable`，要求任务式执行（`execution.taskSupport` 为 `required`）的能力标记为 `unsupported`；其他能力正常可用，被标记的能力不能被选择。
- **刷新时机：**首次成功连接；传统会话收到 `tools/list_changed`；有人用 `ProbeTool` 请求检测。刷新使用触发者的凭据。
- **`ProbeTool`** 指令声明在资源类别下，`owner` 为 `tool`，权限与修改该工具相同（对 `tool_id` 有 @contributor；工具是公共内容，任何 User 和 Resident 都满足）。它接收一个工具 ID，由 ToolService 对 `mount` 为 `mcp` 的工具打开连接（调用方是发起指令的 Resident 或 User）、读取全部能力并刷新快照，返回快照；对内置工具和没有挂载的工具直接返回当前快照。
- 调用时参数按快照里的 schema 校验，不在每次调用时重新列出能力。服务器声称能力不存在时，调用以执行错误返回，并把快照状态置为 `stale`。
- 快照里已不存在的已选能力在工具分栏显示“能力已不存在”，装配时跳过，不改写 Resident 的设置；服务器后来新增的能力不会自动被选中，只出现在分栏里等待勾选。
- 服务器的 `instructions` 与工具的 `usage` 合计不超过 16000 字符，超过时刷新失败，原因写明。
- Resident 的工具分栏和工具页面只读取快照，需要刷新时调用 `ProbeTool`，不自行连接 MCP 服务器。

### Execution 恢复

- 恢复一个被中断的 Execution 时，装配按当前的选择和快照重新生成函数，不再冻结连接文档与能力摘要，也不因快照变化使恢复失败。
- 首次装配为每个函数记录契约摘要（名称、说明、输入 schema 的摘要）作为基线，之后的恢复尝试沿用这份基线、不被覆盖。契约摘要与基线不同的函数，在本次尝试中不再提供，装配记录写明“恢复期间契约已变化”，并发出能力契约变化事件；Resident 选择本身变化时恢复照旧失败。内置工具与 MCP 工具适用同一规则。

### 故障与降级

- ToolService 不可用时，MCP 调用以请求错误“ToolService 不可用”返回，提示稍后重试；连接 ToolService 时最多等待 10 秒让它完成重启。装配只读快照，不依赖 ToolService，Resident 的对话照常开始；内置工具不受影响。
- ToolService 重启时进行中的调用得到“结果未知”，连接全部重新建立，快照不丢。

### 工具说明的送达

- 选中工具的名称、说明和使用方式按会话回执送达（`resident_tool_prompt`）：每个工具的定义有一个指纹，会话里记录已送达的指纹；首次或指纹变化的工具定义放进一个 `<resident-tool-definitions>` 块，随这一轮用户消息送达，不再选中的工具列在 `removed_tool_refs` 里；内容没有变化的不重复送达。这一路径不属于 Prompt 注入的六个类别。
- 工具定义记录包含：`resource_id`、`name`、`title`、`description`、`usage`；MCP 工具再加服务器的 `instructions`；`loading` 为 `on_demand` 的工具再加“能力目录”（每项被选能力的名称与说明首行）；装配中记录的挂载提示 `mount_notes` 照旧。快照里 `instructions` 或能力目录变化时指纹随之变化，下一轮重新送达。
- 单个工具的 `usage` 与 `instructions` 合计不超过 16000 字符。

### 上下文成本与按需载入

- 工具分栏显示每个工具和每项能力的估算大小，按名称、说明与 schema 的 JSON 字符数计。工具详情和分栏用徽标显示能力的只读、幂等、破坏性提示（来自 `annotations`），`readOnlyHint` 为真的能力，对应函数的 `read_only` 为真，由 Harness 已有的“相同读取只回答一次”规则使用（结果相同才合并）；其余提示只用于显示。
- `capability_config.tools` 的每个选择项带 `loading`：`eager`（缺省）或 `on_demand`。保存时写成明确的值。
- **eager**：每个被选中的能力挂载为一个函数，说明和 schema 随函数送达。一轮挂载的函数总数（eager 能力加固定函数）不超过 128 个；超出时按工具选择的顺序挂载到上限，其余能力在装配记录里写明“超出函数上限，未挂载”，工具分栏保存时合计超过上限会提示改用 `on_demand`。
- **on_demand**：被选中的能力不单独挂载。只要这一轮有任何 on_demand 工具被选中，Portal 挂载两个固定函数，它们和其他 Portal 工具一样是 Harness 工具：`tool_describe`（参数：工具名、能力名列表；读取快照，返回各能力的说明与输入、输出 schema）和 `tool_call`（参数：工具名、能力名、`arguments`；经统一调用入口执行）。工具定义的送达内容列出这个工具的名称、说明、`instructions`，以及每项被选能力的“名称 加说明首行”，每行说明最多 160 字符，并写明“先用 `tool_describe` 取参数，再用 `tool_call` 调用”。
- `tool_call` 只解析 Resident 选中的 on_demand 能力，选择之外的能力返回“能力未被提供”的请求错误。参数有误时错误里附带 schema，模型不必先调用 `tool_describe` 也能改正。
- 这种做法在 Provider 的函数列表于对话开始时固定、轮内不能追加函数的前提下也能工作；on_demand 没有“已载入”的会话状态，所以 Fork、子 Agent 和恢复的会话与父对话行为一致。
- **会话工具固定的 Provider**（目前是 Codex：线程恢复和 Fork 时不能追加动态工具，`session_tools_fixed`）：eager 工具的选择变更要在新会话里才生效，装配照现有规则记录为 `pending_session`。`tool_describe` 与 `tool_call` 则在这类 Provider 创建会话时随 `hatg_instruction` 一并提供（只要 Adapter 具备 `portal_tools`），所以 on_demand 工具的新增、删除和能力变化在下一轮就生效；它们不列入必需会话工具，创建时没有带上它们的已有会话仍可继续使用，这时 on_demand 工具标记为 `pending_session`，其定义不送达，直到新会话。其他 Provider 只在有 on_demand 工具被选中的那一轮提供这两个函数。
- **默认选择。**在工具分栏第一次勾选时，能力数不超过 20 个的工具默认 `eager` 并全选；超过 20 个的工具默认 `on_demand` 并全选。已保存的选择不随服务器能力数量变化而改写。
- `mount` 只在 Provider 的 Adapter 具备 `portal_tools` 能力时生效，eager 和 on_demand 一样，不具备时降级为说明性工具（decision_68ec875f4384）。

### 范围

- ToolService 不托管内置工具，也不代理内置工具的调用。
- MCP 部分只接入 tools 与服务器 `instructions`。

## 数据

- ToolService 没有自己的 schema、数据库角色或连接池，所有数据经 ResourceService 读写。
- `tool` 集合的文档增加 `name` 字段，`name` 在 `tool` 集合内唯一，唯一索引在启动迁移里创建一次。
- 新集合 `tool_snapshot` 保存发现快照，见上文“发现快照”。
- Resident 设置里 `capability_config.tools` 的选择项增加 `loading`，缺省为 `eager`。

## 组件职责

| 组件 | 负责 |
| --- | --- |
| ToolService（服务） | MCP 连接的持有、重开与重发、退避、关闭；`tool.call` 与 `ProbeTool`；快照刷新与写入；容量限制；凭据解析与指纹 |
| 工具客户端（库） | 解析工具与能力，路由 MCP 与内置调用；函数命名；结果规整与投影 |
| MCP 传输 | HTTP 用 SDK 传输，stdio 用 Portal 进程运行时拥有的子进程，二者给 SDK 提供消息流 |
| ResourceService 的 tool 提供者 | 工具文档、`name` 唯一性、`tool_snapshot` 集合的读取与整份替换 |
| 装配 | 读取快照，按 `loading` 生成函数与送达内容，生成 `tool_describe`、`tool_call` |
| 工具分栏与工具页面 | 显示快照、状态、估算大小与徽标；选择能力与 `loading`；提供“检测连接” |
