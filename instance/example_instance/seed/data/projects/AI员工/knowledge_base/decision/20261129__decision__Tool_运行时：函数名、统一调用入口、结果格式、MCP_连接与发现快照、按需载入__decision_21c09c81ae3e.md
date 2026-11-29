---
kb_id: decision_21c09c81ae3e
type: decision
project: AI员工
created_at: '2026-11-29'
version:
  number: 7
  created_at: "2026-11-29"
  created_by:
    user: ""
    agent: "resident_9edb49ed68fb"
  updated_at: "2026-11-29T06:08:07Z"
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
# Tool 运行时：内置工具的函数与第三方 MCP 的原生投影

本篇规定 `tool` 资源（decision_68ec875f4384）在运行时怎样到达模型。Portal 下面的 AI 后端（Codex、Claude Code、Kimi、OpenCode、DSH、Antigravity）自己有工具管理能力：它们的 shell、文件编辑、MCP 客户端、连接保持、重连、工具搜索都由后端自己完成。Portal 只做两件后端做不了的事：

- **内置工具**：Portal 自己的功能（Paper、Pulse、Telepus、Notice Board 等）只有 Portal 能执行，后端通过 Portal 提供的桥回调。
- **第三方 MCP 服务器**：Portal 不在调用路径上，只把 Resident 选中的服务器按各后端的原生配置交给后端，由后端自己连接、命名、搜索和调用。Portal 的价值在登记、按 Resident 选择、凭据解析和说明送达。

工具资源的身份、登记、目录页面和 Resident 选择见 decision_68ec875f4384，指令与工具的分界见 decision_898b8911a2ff，Harness 与 Provider 能力见 decision_5c62deb8253a。

## 基本概念

- **工具名（`name`）**：工具在一个部署里唯一的短名称，由 `[A-Za-z0-9_-]` 组成，长度 1 到 32，不含连续两个下划线，`portal` 保留给 Portal 自己的桥。内置工具的工具名是模块名；登记其他工具时由登记者给出。对第三方 MCP 工具，工具名就是它在后端里的服务器名。
- **内置工具的函数名**：模型调用一项内置能力时使用的名字，格式为 `<工具名>__<能力名>`，例如 `telepus__GetTelepusStatus`。`hatg_instruction` 的函数名保持 `hatg_instruction`。
- **投影**：装配时把 Resident 选中的 `mount` 为 `mcp` 的工具翻译成某个后端的原生 MCP 配置，交给后端；后端从此自己管理这条连接。
- **装配**：每轮对话开始前，Portal 依据 Resident 的工具选择，生成这一轮要挂载的内置函数、要投影的 MCP 服务器和要送达的工具说明。

## 设计点

### 内置工具的函数

- 一个内置模块是一个工具，它的每项能力对模型是一个函数，经 Portal 已有的桥回调（Claude 的 SDK MCP 服务器 `portal`、Kimi 的 `mcp.json` 条目、OpenCode 的会话 MCP、Antigravity 的 `mcpServers`、Codex 的 `dynamicTools`）。
- 函数名由工具名、两个下划线和能力名拼成，字符限于 `[A-Za-z0-9_-]`，总长不超过 51 个字符。各 Provider 的完整函数名不超过 64 个字符；Claude 与 Kimi 的适配器把 Portal 工具挂在名为 `portal` 的 MCP 服务器下，函数名前被加上 `mcp__portal__`（13 个字符），其余 Provider 不加前缀，51 取最严的一个。工具名不含连续两个下划线，所以第一个 `__` 前永远是工具名，不同的（工具，能力）组合不会拼出相同的名字。
- 拼出的名字满足限制时原样使用。含有其他字符或超过长度时，非法字符改写为 `_`，名字主体截断到 38 个字符，再加 `_` 和 12 位十六进制校验码，整个名字不超过 51 个字符；校验码取 `(工具 ID, 原始能力名)` 的 SHA-256 前 12 位，因此同一能力每次得到同一个函数名，不同能力不会撞名。
- 调用经 `/api/tools/execute` 同一条通道，结果沿用内置工具现有的返回形态；内置工具不返回图片。
- Provider 的会话工具固定时（Codex 的 `dynamicTools` 在线程恢复和 Fork 时不能追加，`session_tools_fixed`），内置函数的选择变更要在新会话里才生效，装配记录为 `pending_session`；第三方 MCP 不受这个限制（见下文）。

### 工具说明的送达

- 选中工具的名称、说明和使用方式按会话回执送达（`resident_tool_prompt`）：每个工具的定义有一个指纹，会话里记录已送达的指纹；首次或指纹变化的工具定义放进一个 `<resident-tool-definitions>` 块，随这一轮用户消息送达，不再选中的工具列在 `removed_tool_refs` 里；内容没有变化的不重复送达。这一路径不属于 Prompt 注入的六个类别。
- 工具定义记录包含：`resource_id`、`name`、`title`、`description`、`usage`；装配记录的挂载提示 `mount_notes` 照旧。第三方 MCP 工具没有能力列表，后端自己把工具交给模型，这里送达的是登记者写的说明和使用方式。

### 第三方 MCP 的原生投影

- **投影内容。**连接文档给出命令（绝对路径、参数、环境变量与凭据引用，可选 `cwd`）或 HTTP 地址（请求头与凭据引用）。装配时 Portal 以 Resident 的身份读取凭据引用，得到解析后的值，生成各后端的原生配置，服务器名取工具名。
- **选择粒度。**第三方 MCP 工具按整个服务器选择：选中就是该服务器的全部工具对模型可用，模型看到的是后端的原生名字。Portal 不连接服务器，也不保存它的能力列表；Resident 选择项里 `capabilities` 只用于内置工具。
- **Claude Code。**加入 `ClaudeAgentOptions.mcp_servers`（stdio：`command`、`args`、`env`；http：`url`、`headers`），`allowed_tools` 加 `mcp__<工具名>`（整个服务器），并设置 `strict_mcp_config`，使账号目录里已有的 MCP 配置不会串入。投影内容并入会话签名：选择变化时，下一个 turn 开始前断开 CLI 并以 `resume` 重新启动；有 turn 正在运行时追加的输入沿用该 turn 开始时的投影，变化从下一个 turn 起生效，不触发“cannot change Claude Code session options”。
- **Codex。**写入线程配置的 `mcp_servers.<工具名>`（stdio：`command`、`args`、`env`、`cwd`；http：`url`、`http_headers`），随 `thread/start`、`thread/resume`、`thread/fork` 的 `config` 传入；已加载线程的配置变化由 Portal 已有的“配置指纹变化则先卸载再恢复”处理，不改账号共用的 `config.toml`。线程加载后读取 Codex 的 MCP 启动状态（`mcpServerStatus/list` 与 `mcpServer/startupStatus/updated`），写入装配记录；Codex 对写错的配置键不报错，状态记录是发现它们的唯一途径。
- **OpenCode。**每个 session 经 `POST /mcp` 注册 `local`（`command` 数组、`environment`）或 `remote`（`url`、`headers`，`oauth` 为假）条目，并在每个 prompt 的 `tools` 映射里放开 `<工具名>_*`；注册只在账号主机内存里，主机重启后由下一轮装配重新注册。
- **DSH。**每个 Portal DSH session 是一个独立进程，在启动时生成的 `cordis.patch.yml` 里为每个选中的服务器加一行 `@deepseek-ai/dsh-mcp-client`（`serverName`、`transport`、`command`/`args`/`env`/`cwd` 或 `url`/`headers`）；投影列表的摘要并入进程的环境摘要，变化时空闲进程重启。DSH 的 MCP 客户端没有逐工具白名单，按整个服务器选择。
- **Kimi 与 Antigravity 暂不投影。**Kimi 的会话创建接口不接受会话级 MCP，用户级 `mcp.json` 由账号下所有 Resident 共用；Antigravity 目前只确认能声明 HTTP，没有原生工具白名单，非受限会话对任何调用自动放行。对这两个后端，选中的第三方 MCP 工具在装配记录里写明 `provider_mcp_unsupported`，说明与使用方式仍照常送达；以后补上对应的投影适配即可，不影响其他后端。
- Provider 目录新增能力 `native_mcp`，Claude、Codex、OpenCode、DSH 声明具备；装配只对声明了它的后端投影。

### 凭据

- 解析后的凭据值只在构造原生配置的那一刻存在。装配记录、会话回执、恢复检查点、事件和日志里只出现工具 ID 与凭据引用；配置指纹用“引用加凭据内容摘要”计算，凭据轮换会触发重新加载，值本身不落入任何持久记录。
- 凭据值写在后端的配置参数或进程环境里，同机用户可以从进程参数看到，这是各后端原生配置的性质。stdio 子进程的环境只含连接文档的 `env_allowlist` 与凭据引用给出的变量。

### 状态与失败

- 装配之前能确定的失败（后端不支持投影、凭据引用读不到、连接文档无效）写入装配记录；工具带 `required` 时这类失败使本轮装配失败，否则只是观察记录，对话照常进行。
- 服务器启动失败、会话失效、工具调用超时由后端自己处理和报告（Codex 与 Claude 的启动状态写入装配记录，OpenCode 以注册结果为准，DSH 不提供启动状态，记为 `unknown`）。
- 超时：连接文档可选 `startup_timeout_seconds` 与 `tool_timeout_seconds`，投影时映射到各后端的对应配置；没有写时沿用后端默认，Portal 不另设限制。

### 限制

只保留两类：外部系统强加的，和防止一个失控者拖垮别人的。其余一律是软提示（显示大小估算、警告），遇到时截断或警告，不拒绝。

- 函数名总长 51：Provider 的函数名上限 64 减去最长前缀 `mcp__portal__`。
- 工具名长度 32、不含连续下划线、`portal` 保留：DSH 的服务器名上限与函数命名的唯一性。
- 单个工具的说明与使用方式合计不超过 256 KiB：防止存储失控；超过工具分栏显示的估算大小只作提示。
- 连接地址限制 HTTPS 或回环地址的 HTTP、命令必须是绝对路径、地址中不带凭据与查询：沿用现有校验。

### Execution 恢复

- 恢复一个被中断的 Execution 时，内置函数沿用 Portal 已有的契约变化处理（装配基线与能力契约变化事件）；第三方 MCP 按当前选择重新投影，不冻结连接文档或能力摘要，也不因服务器变化使恢复失败。Resident 选择本身变化时恢复照旧失败。

## 数据

- `tool` 集合的文档增加 `name` 字段，`name` 在 `tool` 集合内唯一，唯一索引在启动迁移里创建一次。
- 连接文档删除 `protocol_version`，`timeout_seconds` 缺省不再写入；新增可选 `startup_timeout_seconds`、`tool_timeout_seconds` 与 stdio 的 `cwd`。
- 没有新的服务、表、集合或快照。

## 组件职责

| 组件 | 负责 |
| --- | --- |
| 工具提供者（ResourceService） | 工具文档、`name` 唯一性、连接文档校验 |
| 装配 | 读取选择，生成内置函数，对支持的后端解析凭据并生成原生 MCP 配置，记录观察，生成工具定义 |
| Provider 适配器 | 声明 `native_mcp`，把投影写进各自的原生配置并在选择变化时重新加载，报告启动状态 |
| 后端（Codex、Claude Code、OpenCode、DSH） | 连接 MCP 服务器、命名、搜索、调用、重连 |
| 工具分栏与工具页面 | 登记工具、选择工具与内置能力、显示装配观察 |
