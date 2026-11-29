---
kb_id: decision_21c09c81ae3e
type: decision
project: AI员工
created_at: '2026-11-29'
version:
  number: 1
  created_at: "2026-11-29"
  created_by:
    user: ""
    agent: "resident_9edb49ed68fb"
  updated_at: "2026-11-29T05:08:46Z"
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

# Tool 运行时：函数名、统一调用入口、结果格式、MCP 连接与发现快照、按需载入

本篇规定 `tool` 资源（decision_68ec875f4384）在运行时怎样工作：模型看到的函数叫什么，页面和模型怎样调用同一个工具，调用结果长什么样，MCP 服务器的连接怎样保持，能力列表怎样发现和保存，能力很多时怎样控制上下文成本。工具资源的身份、登记、目录页面和 Resident 选择见 decision_68ec875f4384，指令与工具的分界见 decision_898b8911a2ff。

参照对象：MCP 规范的 Tools 部分（能力的 `inputSchema`、`outputSchema`、`annotations`，两层错误，`structuredContent`，`tools/list_changed`），以及 DeepSeek Harness 的工具与 MCP 实现（带服务器名前缀的稳定函数名、长连接加重连、单一调用流水线、按需载入）。

## 基本概念

- **工具名（`name`）**：工具在一个部署里唯一的短名称，由 `[A-Za-z0-9_-]` 组成，长度 1 到 32。内置工具的工具名是模块名（`paper`、`pulse`、`telepus`、`notice_board`、`research_map`、`template_store`、`hatg_instruction`）；登记 MCP 或其他工具时由登记者给出。工具名只由本地登记决定，服务器自报的名字不参与命名。
- **函数名**：模型调用一项能力时使用的名字，格式为 `<工具名>__<能力名>`，例如 `telepus__GetTelepusStatus`、`github__create_issue`。`hatg_instruction` 的函数名保持 `hatg_instruction`。
- **发现快照**：一个工具当前已知的能力列表及其来源说明，保存在工具运行时数据里，所有 Resident 共用。
- **连接**：Portal 与一个 MCP 服务器之间保持的会话，按（Resident，工具）各持有一条。
- **装配**：每轮对话开始前，Portal 依据 Resident 的工具选择，生成这一轮要挂载的函数和要送达的工具说明。

## 设计点

### 函数名

- 函数名由工具名、两个下划线和能力名拼成，总长不超过 64 个字符，字符限于 `[A-Za-z0-9_-]`，这是各 Provider 对函数名的共同限制。
- 拼出的名字满足限制时原样使用。含有其他字符或超过长度时，非法字符改写为 `_`，超出部分截断，并在末尾加 `_` 和 12 位十六进制校验码；校验码取 `(工具 ID, 原始能力名)` 的 SHA-256 前 12 位，因此同一能力每次得到同一个函数名，不同能力不会撞名。
- 向 MCP 服务器发送 `tools/call` 时只使用原始能力名，函数名不会回传给服务器，也不从函数名反推能力名。
- 工具名唯一，同一工具内能力名唯一，所以函数名在一个 Resident 的一轮对话里唯一。修改工具名后，已有选择仍按工具 ID 和能力名解析，新的函数名从下一轮装配起生效。

### 统一调用入口

- 页面和模型两个通道进入同一个调用服务：先按工具键或工具 ID 和能力名解析，再用快照（内置工具用代码声明）里的输入 schema 校验参数，随后在超时和取消的约束下执行，最后把结果规整成统一的结果格式。
- 模型通道只挂载 Resident 选中的能力，调用服务本身不再检查“是否被选中”（decision_68ec875f4384）。按需载入的能力（见下文）由 `tool_call` 在被选中的范围内解析，这是挂载范围，不是权限检查。
- `idempotency_key` 与 `expected_version` 只对内置工具的操作有意义，MCP 能力忽略它们。
- 默认单次调用超时 60 秒；MCP 连接文档里的 `timeout_seconds` 可以覆盖。Turn 被停止时，进行中的 MCP 请求随之取消。耗时更长的内置工具返回 `call_id` 和“处理中”，之后按 `call_id` 读取结果。

### 结果格式

- 调用结果采用 MCP 的形态：`content` 数组（文本、图片、音频、资源链接、嵌入资源）、可选的 `structuredContent`、`isError`；外加 Portal 的 `call_id` 与状态（`completed`、`processing`、`failed`）。内置工具的结果同样包装成这个形态：数据放进 `structuredContent`，同一份 JSON 序列化后放进一个文本块。
- **两层错误。**调用被拒绝的原因（工具或能力不存在、参数不符合 schema、能力未被提供）作为请求错误返回，带稳定的错误码；调用已经执行但失败（服务器返回 `isError`、超时、连接失败）作为 `isError: true` 的结果返回，文字写明原因，让模型读得到、改得了。参数不符合 schema 的拒绝里附上该能力的输入 schema，模型可以据此直接改正。
- **图片与其他内容。**Provider 能接收图片作为工具结果时，图片原样送达；不能时送达一段说明图片被省略的文字。音频和嵌入资源送达文字说明，资源链接送达名称和地址。
- **输出校验。**能力声明了 `outputSchema` 时，`structuredContent` 按它校验，不符合时作为执行错误返回。
- **体积。**结果过大时沿用 Harness 已有的结果卸载：模型得到预览和读取句柄，不由各个工具自行截断。

### MCP 连接

- 连接按（Resident，工具）持有。首次调用或首次探测时才打开，之后保持；空闲 10 分钟关闭；Resident 的工具选择、工具的 `mount` 或凭据引用变化，以及服务停止时关闭。stdio 服务器是 Portal 所在机器上的一个子进程，Streamable HTTP 服务器由 Portal 所在机器访问。
- 有状态的服务器（浏览器、数据库会话）因为连接保持，跨多次调用保留自己的状态。
- 连接丢失或服务器会话失效后，下一次调用重新打开连接；服务器未受理的调用重发一次，已经受理的调用作为执行错误返回，不重发。重新打开失败时，按 1 秒起每次加倍、最长 30 秒的间隔退避，退避期内的调用立即以“连接暂不可用，N 秒后重试”作为执行错误返回。
- 装配不打开连接，只读取发现快照，所以对话开始不等待任何 MCP 服务器。
- stdio 子进程的环境由清洗后的主机环境加连接文档显式给出的变量组成，名称匹配 `KEY|PASSWORD|SECRET|TOKEN` 的主机变量不会传给子进程；凭据只通过连接文档里的凭据引用取得。

### 发现快照

- 快照保存：能力列表（名称、标题、说明、输入 schema、可选的输出 schema 与提示 `annotations`）、服务器返回的 `instructions`、发现时间、状态（`ok`、`failed`、`stale`、`never`）与失败原因。内置工具的快照是代码声明，服务启动登记时更新，状态恒为 `ok`。
- 刷新时机：首次成功连接；已打开的连接收到 `tools/list_changed` 通知；有人用 `ProbeTool` 指令请求检测。刷新使用触发者的凭据，结果写入工具共用的快照。刷新失败时保留上一份快照，只更新状态与失败原因。
- `ProbeTool` 指令接收一个工具 ID，对 `mount` 为 `mcp` 的工具打开连接、读取全部能力（沿用现有的分页与数量上限）并刷新快照，返回快照；对内置工具和没有挂载的工具直接返回当前快照。`ReadResource` 读取工具时，结果包含快照。
- 调用时参数按快照里的 schema 校验，不在每次调用时重新列出能力或比较摘要。服务器声称能力不存在时，调用以执行错误返回，并把快照状态置为 `stale`，等待下一次刷新。
- 快照里已不存在的已选能力在工具分栏显示“能力已不存在”，装配时跳过，不改写 Resident 的设置；服务器后来新增的能力不会自动被选中，只出现在分栏里等待勾选。
- 能力有数量与尺寸上限：每个工具不超过 1024 项，输入 schema 只允许同文档内的 `$ref`，不满足的能力整份快照刷新失败。服务器的 `instructions` 与工具的 `usage` 合计不超过 16000 字符，超过时刷新失败，原因写明。

### 上下文成本与按需载入

- 工具分栏显示每个工具和每项能力的估算大小，按名称、说明与 schema 的 JSON 字符数计。工具详情和分栏用徽标显示能力的只读、幂等、破坏性提示（来自 `annotations`），这些提示只用于显示。
- `capability_config.tools` 的每个选择项带 `loading`：`eager`（缺省）或 `on_demand`。保存时写成明确的值。
- **eager**：每个被选中的能力挂载为一个函数，说明和 schema 随函数送达。
- **on_demand**：被选中的能力不单独挂载。只要这一轮有任何 on_demand 工具被选中，Portal 挂载两个固定函数：`tool_describe`（参数：工具名、能力名列表；返回各能力的说明与输入、输出 schema）和 `tool_call`（参数：工具名、能力名、`arguments`；经统一调用入口执行）。工具定义的送达内容列出这个工具的名称、说明、`instructions`，以及每项被选能力的“名称 加说明首行”，每行说明最多 160 字符，并写明“先用 `tool_describe` 取参数，再用 `tool_call` 调用”。
- `tool_call` 只解析 Resident 选中的 on_demand 能力，选择之外的能力返回“能力未被提供”的请求错误。第一次调用参数有误时，错误里附带 schema，模型不必先调用 `tool_describe` 也能改正。
- 这种做法在 Provider 的函数列表于对话开始时固定、轮内不能追加函数的前提下也能工作；on_demand 没有“已载入”的会话状态，所以 Fork、子 Agent 和恢复的会话与父对话行为一致，不丢失也不需要重新载入。
- **默认选择。**在工具分栏第一次勾选时，能力数不超过 20 个的工具默认 `eager` 并全选；超过 20 个的工具默认 `on_demand` 并全选。已保存的选择不随服务器能力数量变化而改写。
- `mount` 只在 Provider 的 Adapter 具备 `portal_tools` 能力时生效，eager 和 on_demand 一样，不具备时降级为说明性工具（decision_68ec875f4384）。

### 范围

- MCP 部分只接入 tools 与服务器 `instructions`。资源（resources）和提示模板（prompts）不接入；服务器通过资源链接返回的地址，以名称与地址的文字送达模型。
- 连接凭据只使用连接文档里的凭据引用；需要 OAuth 授权流程的服务器暂不支持登记。

## 组件职责

| 组件 | 负责 |
| --- | --- |
| 调用服务 | 解析工具与能力、校验参数、超时与取消、规整结果、幂等 |
| MCP 连接管理 | 按（Resident，工具）持有连接、空闲关闭、重连与退避、通知刷新 |
| 发现快照 | 保存能力列表、`instructions`、状态；由首次连接、通知和 `ProbeTool` 刷新 |
| 装配 | 读取快照，按 `loading` 生成函数与送达内容，生成 `tool_describe`、`tool_call` |
| 工具分栏与工具页面 | 显示快照、状态、估算大小与徽标；选择能力与 `loading`；提供“检测连接” |
