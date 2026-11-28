---
kb_id: decision_68ec875f4384
type: decision
project: AI员工
created_at: '2026-11-29'
version:
  number: 1
  created_at: "2026-11-29"
  created_by:
    user: ""
    agent: "resident_9edb49ed68fb"
  updated_at: "2026-11-28T16:37:16Z"
  updated_by:
    user: ""
    agent: "resident_9edb49ed68fb"
importance: 8
ai_generated: true
links:
  source: []
  related:
  - decision_4a9ba5dfada6
  - decision_355ed742bca5
  - decision_2f67ed28db67
  - decision_8b2fa224616b
  - decision_5c62deb8253a
  - decision_ad3e21094f14
  - decision_600ae27b0538
  supersedes: []
  derived_from: []
---

# Tool 资源：工具的统一身份、目录与 Resident 选择

Resident 的模型在一轮对话中能够调用的“工具”，包括 Portal 自己提供的工具（例如调用 HATG ISA 的 `hatg_instruction`）、各项应用工具，以及通过 MCP 连接的外部工具。本篇规定它们作为一种统一资源 `tool` 的身份、目录页面和 Resident 选择方式：每个工具有 `tool_<码>` 形式的统一 ID，Resource 区有“工具”页面浏览它们，Resident 的“工具”分栏用工具 ID 记录选择。

统一 ID 与地址见 decision_4a9ba5dfada6，资源类型声明见 decision_355ed742bca5，Resource 页面的类别导航见 decision_2f67ed28db67，Resident 的运行设置与 capability_config 见 decision_8b2fa224616b，Harness 与 Harness 工具见 decision_5c62deb8253a，工具调用的授权仍由权限方案决定（decision_600ae27b0538）。

## 基本概念

- **工具（tool）**：Portal 可以提供给 Resident 模型调用的一项能力，有名称、说明、输入参数和执行方。一个工具对应一个 `tool` 资源，ID 为 `tool_<12 位小写十六进制码>`。
- **工具种类（kind）**：工具资源的一个属性，取 `harness`、`application` 或 `mcp`。
  - `harness`：由 Agent Harness 在 Portal 内执行的工具，例如 `hatg_instruction`（调用 HATG ISA 指令）、`search_portal_resource`、`read_portal_resource`、`read_harness_artifact`、`search_harness_artifact`、`jev_decide`、`get_session_environment`。一个工具一个资源；`hatg_instruction` 作为一个整体是一个工具，它能调用的各条指令仍属于指令集，不各自成为工具。
  - `application`：由 Portal 的功能提供、按应用工具声明登记的操作，例如 Paper 的 BibTeX 导出。一条声明一个工具。
  - `mcp`：一个 MCP 服务器的连接。连接保存启动方式或地址，连接后发现的 MCP 工具列表是这个资源的内容；一个连接一个资源。
- **工具键（tool_key）**：系统登记的工具（`harness`、`application`）在代码中的稳定名称，例如 `harness:hatg_instruction`、`application:paper.export_bibtex`。同一个工具键在一个部署中始终对应同一个工具 ID。
- **工具目录**：Resource 区“工具”页面和 `SearchResources(resource_type=tool)` 给出的工具清单。
- **MCP 连接**：`tfi.mcp-connection.v1` 文档，描述一个 MCP 服务器的传输方式（`stdio` 命令或 `streamable_http` 地址）、超时和凭据引用；凭据本身是另外的资源，连接只保存引用。

## 设计点

### 类型与身份

- **`tool` 是一种资源类型。** 声明文件 `config/resource-types/tool.json`：`category` 为 `resource`，`scope` 为 `shared`（工具位于权限方案资源树的“共享”下，与设备同类），`registerable` 为 true（仅 `mcp` 种类可由用户登记），`catalog_section` 为 `tool`，提供者为 `management_portal.resources.providers.tool`。统一 ID 语法与随机码规则不变，历史例外不增加。
- **一个工具只有一个 ID，名称和路径不能代替它。** `hatg_instruction` 在 Resident 设置、页面、审计和日志中都以它的工具 ID 出现；工具的显示名称与说明可以改，ID 不变。
- **系统工具由 Portal 登记，不由用户创建。** 服务启动时，各功能把自己的 `harness` 与 `application` 工具声明交给工具提供者，提供者按工具键幂等登记：键已有 ID 就复用，没有就新建并记录键与 ID 的对应；声明中已不存在的工具标为“不可用”，不删除资源，已有的 Resident 选择因此仍能解析到这个 ID 并显示不可用，而不是悬空。系统工具不能由 `RegisterResource` 创建，也不能被 `UnregisterResource` 撤销。
- **Dev 与 Release 读同一份工具资源。** 登记以数据库中的对应记录为准，两个部署同时启动不会为同一个键产生两个 ID。

### 工具资源的内容

- **所有工具共有的内容**：`kind`、`tool_key`（`mcp` 种类为空）、`title`、`description`、`availability`（`available`、`unavailable`、`unchecked`）、输入参数说明（名称、类型、必填、说明）和执行方说明（执行它的功能或服务）。
- **`mcp` 种类另有**：连接文档（传输方式、超时、凭据引用，不含凭据正文）、最近一次连接检查的时间与结果、发现的 MCP 工具列表（名称、说明、输入 schema）。
- **登记 `mcp` 工具**：`RegisterResource`，`resource_type` 为 `tool`，`fields` 给出 `kind: mcp`、`title`、`description` 与连接文档。连接文档按 `tfi.mcp-connection.v1` 校验：协议版本固定，`stdio` 的命令必须是绝对路径，`streamable_http` 的地址必须是 HTTPS 或回环地址的 HTTP，不允许地址中带凭据或查询，凭据只能写成对凭据资源的引用。修改连接用 `UpdateResource`，撤销用 `UnregisterResource`；撤销一个仍被 Resident 选中的工具时，选择记录保留并显示该工具已不存在，不自动改写 Resident 的设置。
- **连接检查**：`CheckTool(resource_id)` 对一个 `mcp` 工具执行一次连接与工具发现，返回状态、协议版本和发现的工具列表，更新资源中的最近检查结果；对 `harness` 与 `application` 工具返回其当前可用状态。检查只读取外部服务，不改变 Resident 的设置，不自动扩大任何 Resident 的选择。

### Resident 怎样选择工具

- **`capability_config` 中的 `tools` 与 `mcp` 分组都用工具 ID 作引用。** `tools` 分组的 `ref` 必须是 `harness` 或 `application` 种类的工具 ID；`mcp` 分组的 `ref` 必须是 `mcp` 种类的工具 ID，并保留“选中的 MCP 工具名称”列表（省略或 `[]` 表示没有选择任何工具，不解释为全部）。分组与工具种类不符、ID 不存在、重复引用都在保存时拒绝。
- **`hatg_instruction` 等平台必备的 Harness 工具对每个 Resident 始终提供。** 它们有对应的工具资源，在 Resident 的“工具”分栏里显示为“始终提供”，不能取消选择，也不出现在 `capability_config` 中；其余 `harness` 工具和 `application` 工具由用户在分栏中选择。
- **选择不授予权限。** 工具被选中只表示这一轮对话装配它；调用时的授权仍由工具背后的指令和权限方案决定，应用工具和 MCP 凭据的读取权限也不因选中而扩大。
- **旧引用的升级。** 已保存的 `application:<名称>` 引用按工具键换成对应工具 ID；`mcp` 分组中指向文档的引用，升级时为每个连接文档登记一个 `mcp` 工具资源（连接内容复制进工具资源，原文档不改动），再把引用换成新工具 ID。升级是一次性的，之后保存的配置不再接受旧形式的引用。

### “工具”页面

- **Resource 区新增“工具”类别（`/resource/tool`），使用 Resource Catalog 页面（decision_2f67ed28db67）。** 页头与其他资源页面相同，类别导航中增加“工具”；列表以 `resource_type=tool` 查询资源索引，保留搜索、重新加载、空列表和查询失败状态。
- **卡片显示**：名称、种类标签（Harness、应用、MCP）、说明摘要、可用状态；`mcp` 卡片另显示发现的工具数量。项目筛选对工具不适用，不显示。
- **详情由页内宿主打开，**显示：基本信息（ID、种类、工具键）、输入参数说明、执行方；`mcp` 种类另显示连接摘要（传输方式、命令或地址、凭据引用名称，不显示凭据内容）、最近检查结果和发现的工具列表，并提供“检查连接”（调用 `CheckTool`）、编辑和删除；有权限时才显示这些操作。`harness` 与 `application` 工具只读。
- **“登记 MCP”入口在页面工具栏。** 表单填写名称、说明和连接文档；提交调用 `RegisterResource`，成功后打开新工具的详情并重新读取列表；登记后建议立即“检查连接”，但不自动检查。
- **页面不修改 Resident 的设置。** 谁使用某个工具由各 Resident 的“工具”分栏管理；页面不提供批量给 Resident 加工具的入口。

### 权限

- **读取工具资源和浏览工具页面与读取共享资源相同**（对“共享”的 `@viewer`）。
- **登记、修改、撤销 `mcp` 工具和 `CheckTool` 要求对“共享”的 `@admin`。** 一个 `stdio` 连接会在 Portal 主机上启动本机进程，连接检查与每次调用都会执行它，所以不放宽给普通用户或 Resident；是否把某个 MCP 工具提供给某个 Resident，由有权修改该 Resident 设置的人在“工具”分栏选择。
- **默认方案中，`CheckTool` 是一个新的 A 元素，**挂在管理级节点下，与修改工具的要求一致；工具的登记、修改、撤销沿用资源指令的 `place` 规则（落在“共享”）。

### 指令

- `RegisterResource`、`UpdateResource`、`UnregisterResource`、`SearchResources`、`ReadResource` 对 `tool` 类型的行为按资源指令规范（decision_ad3e21094f14）；类型能力由 `GetResourceType("tool")` 给出：`registerable` 为 true，`updatable` 为 true，`unregisterable` 为 true（仅对 `mcp` 种类的实例生效，系统工具的请求返回明确的资源域拒绝原因）。
- `CheckTool(resource_id)` 是本类型唯一新增的指令：只读外部服务、不改变业务状态（符合“Check”的定义），需要系统才能完成（启动 MCP 进程或连接外部服务），所以是指令。参数、结果、权限要求和错误由资源指令规范的指令表给出。

### 故障与恢复

- **MCP 服务器不可达、协议不符或超时：**`CheckTool` 返回失败状态与错误原因，工具资源标为 `unavailable`；已选中它的 Resident 在下一轮装配时看不到该工具并记录原因，不阻塞其他工具。
- **系统工具的声明消失（功能被移除）：**对应资源标为 `unavailable`，Resident 的选择保留并显示“已不可用”，重新安装功能后同一个工具键恢复为原来的 ID。
- **登记并发：**同一个工具键并发登记返回同一个 ID。

## 组件职责

| 组件 | 负责 |
| --- | --- |
| 工具提供者（`providers/tool`） | 登记系统工具、校验并保存 MCP 连接、撤销、可用状态、`CheckTool` 的执行 |
| 各功能的工具声明 | 声明自己提供的 `harness` 与 `application` 工具及其工具键、参数和说明 |
| Resident 设置 owner | 保存 `capability_config`，校验引用是已存在、种类匹配的工具 ID |
| Resource Catalog 页面 | 工具目录、卡片、详情、MCP 登记表单 |
| Resident 菜单“工具”分栏 | 选择工具，保存携带 `settings_revision` |
