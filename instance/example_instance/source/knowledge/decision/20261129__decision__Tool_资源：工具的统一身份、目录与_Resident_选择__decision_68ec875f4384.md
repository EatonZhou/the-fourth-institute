---
kb_id: decision_68ec875f4384
type: decision
project: AI员工
created_at: '2026-11-29'
version:
  number: 28
  created_at: "2026-11-29"
  created_by:
    user: ""
    agent: "resident_9edb49ed68fb"
  updated_at: "2026-11-30T07:41:03Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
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

“工具”是 Resident 在工作中使用的一项能力：调用 HATG ISA 的 `hatg_instruction`、一个 MCP 服务器、一个 EDA 命令行软件、一个外部服务，都是工具。本篇规定它们统一成一种资源 `tool` 的身份、内容、目录页面和 Resident 选择方式：每个工具有 `tool_<码>` 形式的统一 ID，Resource 区有“工具”页面浏览它们，Resident 的“工具”分栏用工具 ID 记录选择。

资源本身不规定工具的调用格式，也不给工具分种类：一个工具是什么、怎样使用，由它的说明和使用方式写明；Portal 只在工具带有“接入方式”时，才把它接成模型可直接调用的函数。

工具在运行时怎样到达模型（内置工具的函数名与第三方 MCP 的原生投影）见 decision_21c09c81ae3e。统一 ID 与地址见 decision_4a9ba5dfada6，资源类型声明见 decision_355ed742bca5，Resource 页面的类别导航见 decision_2f67ed28db67，Resident 的运行设置与 capability_config 见 decision_8b2fa224616b，上下文来源见 decision_c616d197abbb，Harness 见 decision_5c62deb8253a。

## 基本概念

- **工具（tool）**：一个模块级的能力包，对应一个 `tool` 资源，ID 为 `tool_<12 位小写十六进制码>`。一个模块的各种功能属于同一个工具：一个 MCP 服务器是一个工具（它的各个工具由后端自己管理），Telepus 是一个工具，Paper 的各项操作是一个工具，不为每个操作单独登记。
- **能力（capability）**：内置工具里的一个具体操作，有名称、说明和输入参数，由对应模块声明；Resident 选择内置工具时按能力勾选。MCP 工具和没有接入方式的纯说明性工具没有 Portal 一侧的能力列表，MCP 服务器的各个工具由后端自己发现和管理，Resident 按整个服务器选择。
- **工具名（name）**：带 `mount` 的工具在一个部署里唯一的短名称，只含字母、数字和下划线，1 到 20 个字符，不含连续两个下划线，`portal`、以 `ptl` 开头的名字和内置模块名保留；纯说明性工具不需要工具名。内置工具的函数名由它和能力名组成，MCP 工具的工具名是它在后端里的服务器名（decision_21c09c81ae3e）。
- **说明（description）**：这个工具做什么，一两句话到一段话。
- **使用方式（usage）**：怎样使用它的文字：命令、参数约定、调用示例、注意事项。对没有接入方式的工具，这段文字就是模型使用它的依据。
- **接入方式（`mount`，可选）**：说明 Portal 怎样把这个工具接成模型可直接调用的函数。没有这一项的工具是纯说明性的：模型按使用方式，用自己的 shell 或其他手段使用它，Portal 不介入。接入方式带一个 `type`，由对应的接入适配器解释：
  - `builtin`（内置）：Portal 自己执行的一个模块，`name` 指明是哪一个模块，例如 `hatg_instruction`、`telepus`、`paper`；模块声明的各个操作就是这个工具的能力。
  - `mcp`：一个 MCP 服务器的连接（MCP 连接文档：`stdio` 命令或 `streamable_http` 地址、超时、凭据引用）。一个 MCP 服务器是一个工具；Portal 不连接它，也不保存它的工具列表，选中后由后端按原生配置连接并调用。
  - 以后新增的接入方式由新增适配器登记，不改变工具资源本身。
- **工具键（tool_key）**：Portal 自己提供的工具在代码里的稳定名称，例如 `builtin:hatg_instruction`。同一个工具键在一个部署中始终对应同一个工具 ID。用户登记的工具没有工具键。

## 设计点

### 类型与身份

- **`tool` 是一种资源类型。** 工具的类型声明规定：`category` 为 `resource`，`registerable` 为 true，`catalog_section` 为 `tool`，工具位于“公共内容”（不属于任何 Project，所有 User 和 Resident 都能登记、修改和删除，与权限方案对公共内容的规定一致，decision_600ae27b0538）。统一 ID 语法与随机码规则不变。
- **一个工具只有一个 ID，名称和路径不能代替它。** `hatg_instruction` 在 Resident 设置、页面、审计和日志中都以它的工具 ID 出现；名称、说明和使用方式可以改，ID 不变。
- **工具不记登记人，也不记可用状态。** 工具正文与版本审计分别保存；谁在何时改了什么由资源的版本审计记录；工具能不能用，在使用它的时候由后端或接入适配器发现并报告（装配时记录原因），不保存在资源里。

### 工具资源的内容

- **所有工具都有：** `name`、`title`、`description`、`usage`，可选 `mount`。`name` 在一个部署里唯一，内置工具的 `name` 是模块名。
- **登记：** `RegisterResource`，`resource_type` 为 `tool`，`fields` 给出 `name`、`title`、`description`、`usage` 和可选的 `mount`；`GetResourceType("tool").contracts` 给出字段契约。修改用 `UpdateResource`，撤销用 `UnregisterResource`。修改按字段合并，省略的字段保持不变，`mount: null` 移除挂载；合并后的说明与使用方式按 UTF-8 编码合计不超过 256 KiB。修改可携带读取时的 `expected_version`，版本过期时拒绝，不覆盖其他修改。
- **挂载内容有明确的传递形式。** 内置接入为 `{type: "builtin", name: "实际模块名"}`；MCP 挂载为 `{type: "mcp", connection: <连接文档>}`。没有挂载时省略 `mount`。
- **`mount` 的校验由对应适配器负责。** `builtin` 的 `name` 必须是 Portal 实际提供的模块名；`mcp` 的连接按连接文档的格式校验（文档里没有协议版本字段，可选 `startup_timeout_seconds`、`tool_timeout_seconds` 与 stdio 的 `cwd`），只校验形状：`stdio` 给出命令，`streamable_http` 给出 URL，地址中不带凭据与查询，`env` 与请求头的取值只写成对凭据资源的引用，超时大于 0；命令是否绝对路径、HTTP 还是 HTTPS 都不限制，由后端按自己的规则运行。
- **Portal 自己提供的工具由 Portal 登记和维护。** 服务启动时，Portal 按工具键幂等登记：键已有 ID 就复用，没有就新建并记录键与 ID 的对应；这些工具的 `mount` 为 `builtin`，其 `name`（模块名）、说明和使用方式由代码声明；使用方式只写这个模块的整体用法，各项能力的参数 schema 来自能力声明，不重复写进使用方式。用户不能修改或撤销它们（修改会在下一次启动时被恢复，所以直接拒绝）。声明已不存在的工具，资源保留，Resident 的选择仍能解析到它。Dev 与 Release 同时启动时，同一个键只产生一个 ID。 索引初始化只建立现行唯一约束，不补写用户工具名称，不改变工具版本或追加迁移审计。历史工具的名称转换属于显式离线维护。
- **Portal 的功能模块随系统带来的能力都是 Portal 自带的工具，没有“应用工具”这一类；一个模块是一个工具，它的各个操作是这个工具的能力。**现有的自带工具：`builtin:paper`（导出 BibTeX、翻译绑定）、`builtin:pulse`（读取、发布、取消发布）、`builtin:telepus`（微信绑定与通知、Telegram 绑定、状态与启停）、`builtin:notice_board`（帖子与回复）和 `builtin:research_map`（研究地图）以及 `builtin:hatg_instruction`；模板商店是指令，不是工具。工具键为 `builtin:<模块>`，各功能通过 `tools.handlers`、`tools.declarations` 贡献。页面和 Resident 通过同一个工具调用通道（`/api/tools/execute`）调用，请求给出工具（键或 ID）、操作名和参数；工具能力与指令共用声明、内核和路由，处理函数在声明所属的拥有服务里执行（Web 或 SocietyService 等），Effect 脚本与 RunScript 脚本用同样的能力名调用（decision_898b8911a2ff）；页面代码用工具键，服务端解析成工具 ID。以后 Portal 扩展出来的新功能同样以一个工具的形式提供。指令与工具的分界见 decision_898b8911a2ff。

功能包分别提供工具能力声明和拥有服务的处理函数。运行时装配按已安装功能配对能力与执行路由；ResourceService 普通读取和启动不把磁盘声明同步到库。内置 Tool 内容由显式发布或新实例安装调用资源属主：发布从 Release 当前完整提交的不可变源码快照加载声明，新实例从通过完整清单校验的 engineering 包源码加载。显式安装依工具键幂等登记，内容与版本审计同事务提交；重复安装不增加版本，失败不提交部分内容并可重试。未提交的 Dev/Release 编辑不参与安装。移除声明仍保留旧工具身份、历史绑定与审计；用户登记工具的编辑和删除不被复原。拥有服务内核仍按真实调用者授权并执行。发布回执记录源码提交或安装包摘要及声明摘要，内容安装失败时保留真实发布阶段、尚不排队激活。

Tool 的当前记录与版本审计由 ResourceService 的 tool_storage 负责，分别保存在既有 resource_registry schema 的 tool_records、tool_revisions；身份、版本和唯一工具键/名称有表级约束，完整记录仍按原 JSONB/路径编码保存。Tool 不再使用泛型 registry_documents；registry_collections 的两个计数仍承担投影失效通知合同。显式安装遇到旧 Tool 集合必须拒绝，存量转换由外置维护器在退出旧 writer 的切换步骤内完成：共用写锁后复核预检、逐条复制与回读、删除旧集合、加数据库写入围栏，同事务提交；失败整体回滚。恢复保留切换后已提交的记录与审计，不以旧快照覆盖并发新值。普通读与写均无旧新双读或自动迁移。

### 工具与 Skill

- Skill 记录“怎样做一类工作”的知识和流程，工具记录“一项可以使用的能力”：一个软件、一个服务、一个 MCP 服务器、一个 Portal 函数。没有 `mount` 的工具和 Skill 都以文字进入上下文，区别在内容的性质：Skill 讲做法，工具讲能力是什么、怎样调用它。两者各自登记、各自选择，互不替代。

### 调用的返回

- **工具对调用者只暴露名称、说明、使用方式和输入输出，实现方式对调用者透明。**一个内置工具是一段代码，还是背后由 Lineage 和 Resident 完成的智能功能，工具协议不区分，工具资源里也不记录承担它的 Lineage 或 Resident，这属于各功能自己的 Design。
- **调用可以先被接受、之后再给出结果。**耗时较长的工具（例如由 Lineage 和 Resident 完成的智能功能）在调用时返回 `call_id` 和“处理中”的状态；调用者之后按 `call_id` 读取结果，状态变为完成或失败。重复提交同一个幂等键得到的是第一次登记的调用，不重复执行。立即完成的工具直接在这次响应里给出结果。

### Resident 怎样选择工具

- **`capability_config` 的 `tools` 分组用工具 ID 作引用。** 保存时校验引用的工具存在、不重复；每个选择项由 `ref`（工具 ID）、`enabled`、`required` 组成，内置工具再带 `capabilities`（选中的能力名称）：省略或 `[]` 表示没有选择任何能力，不解释为全部；工具分栏默认勾选全部能力，保存时写成明确的名称列表。MCP 工具的选择项没有 `capabilities`，选中即整个服务器。原来的 `mcp` 分组并入 `tools` 分组，`skills` 分组不变。
- **选中的每个工具，Portal 把它的名称、说明和使用方式放进上下文，**让模型知道它的存在和用法；带 `mount` 的工具再按接入方式到达模型：内置工具的每个被选中的能力是一个函数，函数名为 `<工具名>__<能力名>`，没有被选中的能力不挂载；MCP 工具由 Portal 投影成后端的原生 MCP 配置，后端自己连接和调用（decision_21c09c81ae3e）。没有 `mount` 的工具，Portal 不执行它。
- **上下文按会话回执送达（decision_21c09c81ae3e）：**每个工具的定义有指纹，首次或指纹变化的定义以 `<resident-tool-definitions>` 块随用户消息送达，不再选中的工具列在 `removed_tool_refs` 里，内容没有变化的不重复送达；这一路径独立于 Prompt 注入的六个类别（decision_c616d197abbb）。单个工具的说明与使用方式按 UTF-8 编码合计不超过 256 KiB（只防存储失控），分栏显示估算大小作提示，不因篇幅拒绝。工具内容修改后，已有会话不重建：新内容在下一次送达时生效。会话工具固定的 Provider 上，内置函数列表的变化在新会话里才生效（decision_21c09c81ae3e）。
- **`mount` 在 Provider 的 Adapter 具备对应能力时生效（decision_5c62deb8253a）：** `builtin` 需要 `portal_tools`，`mcp` 需要 `native_mcp`。不具备时工具降级为说明性：说明和使用方式照常进入上下文，装配记录注明未能挂载。
- **Harness 插件自己提供给模型的函数**（搜索与读取资源、读取卸载的结果、Jev 决策、读取会话环境）由 Harness 配置控制，不是 `tool` 资源，也不出现在“工具”分栏里。
- **`hatg_instruction` 对每个 Resident 始终提供。** 它有自己的工具资源，在 Resident 的“工具”分栏里显示为“始终提供”，不能取消，也不出现在 `capability_config` 中。
- **登记、选择和使用是三件事。** 登记只是让工具有了身份和说明，任何人都可以登记；选择由有权修改某个 Resident 设置的人在“工具”分栏完成；使用发生在 Resident 的对话里。配置在 Resident 上的工具，Resident 可以任意使用：Portal 不对“使用已选工具”增加任何工具级的权限检查，也没有相关代码。工具运行起来能做什么（例如工具本身可以执行 `sudo`）由工具和它所在的环境决定，不在 Portal 的权限管理范围内，登记、修改和选择也不因此增加额外限制。`mount` 为 `builtin` 的函数执行的是 Portal 自己的操作，操作本身的权限按它所属指令或操作的规定，不因它是工具而增加或减少。
- 已保存的 `application:<名称>` 引用换成对应内置工具的 ID，原来的操作成为该工具被选中的能力（例如 `application:paper.export_bibtex` 成为 `builtin:paper` 的 `ExportPaperBibtex`）；`mcp` 分组里指向连接文档的引用，升级时为每个连接文档登记一个 `mount` 为 `mcp` 的工具（连接内容复制进来，原文档不改），再把引用换成新工具 ID，整个服务器被选中。**旧配置的改写。** 旧形式的数据一次性改写成现在的形式，代码只认现在的形式，不保留兼容分支，也不按版本判断数据。

### “工具”页面

- **Resource 区新增“工具”类别（`/resource/tool`），使用 Resource Catalog 页面（decision_2f67ed28db67）。** 页头与其他资源页面相同，类别导航中增加“工具”；列表以 `resource_type=tool` 查询资源索引，保留搜索、重新加载、空列表和查询失败状态。工具不属于 Project，不显示项目筛选，也不提供语义检索。
- **卡片显示**名称、说明摘要，以及一枚表示接入方式的小标签（Portal、MCP；没有接入方式不显示标签）。
- **详情由页内宿主打开，**显示 ID、工具名、名称、说明、使用方式和接入方式，内置工具再显示能力列表和估算大小；接入方式只显示摘要（MCP 只显示传输方式、命令或地址和凭据引用名称，不显示凭据内容）；Portal 自己提供的工具只读，用户登记的工具可以编辑和删除。
- **页面工具栏有“登记工具”入口。** 表单填写名称、说明、使用方式，可选择添加接入方式（Portal 函数无需手填，MCP 填写连接）；提交调用 `RegisterResource`，成功后打开新工具的详情并重新读取列表。
- **页面不修改 Resident 的设置。** 谁使用某个工具由各 Resident 的“工具”分栏管理。

### 指令

本类型不新增指令：登记、修改、撤销、搜索、读取都用资源指令（decision_ad3e21094f14）。`GetResourceType("tool")`：`registerable`、`updatable`、`unregisterable` 均为 true；Portal 自己提供的工具的修改与撤销请求返回明确的资源域拒绝原因。

### 故障与恢复

- **挂载失败**（`builtin` 函数已不存在、Provider 不能挂载或不能投影 MCP、凭据引用读不到）：这一轮对话仍然正常进行，失败的工具不挂载，原因随装配记录一起保存，其他工具不受影响；工具的说明和使用方式仍照常放进上下文，并注明未能挂载。选择项带 `required` 的工具在这类失败时使本轮装配失败。MCP 服务器连接失败、会话失效等运行时故障由后端自己处理和报告（decision_21c09c81ae3e）。
- **选中的工具已被删除：**选择记录保留并在“工具”分栏显示“工具已不存在”，不自动改写 Resident 的设置，装配时跳过。

## 组件职责

| 组件 | 负责 |
| --- | --- |
| 工具提供者 | 登记（含 Portal 自己提供的工具）、校验字段、修改、撤销、地址解析与读取 |
| 接入适配器（`builtin`、`mcp` 等） | 校验各自的 `mount`，装配时把工具接成模型可调用的函数并报告失败 |
| Resident 设置 owner | 保存 `capability_config`，校验引用是已存在的工具 ID |
| 上下文装配 | 把选中工具的名称、说明和使用方式放进上下文 |
| Resource Catalog 页面 | 工具目录、卡片、详情、登记表单 |
| Resident 菜单“工具”分栏 | 选择工具，保存携带 `settings_revision` |
