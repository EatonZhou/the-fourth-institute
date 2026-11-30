---
kb_id: decision_b6e74d78f7b6
type: decision
project: AI员工
created_at: '2026-07-26'
version:
  number: 47
  created_at: "2026-07-26"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-30T10:00:41Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 10
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/service_mutations.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/locking.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/providers/collaboration.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_resource_owner_unregistration.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/hatg/test_workspace_resource_rename.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/workspace/store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/providers/workspace.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/http_resources.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/service.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/runtime.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/registration.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/contracts.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/access.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/query.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/index_runtime.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/providers/__init__.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/workbench/integration/resource_index_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/resource_views.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/knowledge_item_chat_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/knowledge_board_lan/knowledge_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/mutation.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/providers/__init__.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/server.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/transport.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/rpc_auth.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/project_resources/test_resource_service.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_resource_service_process.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/web/test_resource_portal_routes.py
  related:
  - decision_4648f7fa3295
  - decision_36f46b395d8e
  - decision_cf27d39e39cd
  - decision_8dc6b3d03ca7
  - decision_4a9ba5dfada6
  - decision_34158fdd4078
  - decision_3ece26686464
  - decision_8273271b67b1
  - decision_b820faf42218
  - decision_600ae27b0538
  - decision_4aa13bc21e8e
  supersedes: []
  derived_from:
  - decision_8dc6b3d03ca7
---
# ResourceService 调用协议：查询、读取、变更与动作

Portal 页面、Resident 和 Portal 的其他服务都通过 ResourceService 查询和操作资源（`decision_cf27d39e39cd`）。本 Design 是它的调用协议：逐个说明调用方可以使用哪些方法，每个方法接收什么参数、返回什么结果、在什么情况下失败，以及跨进程调用时请求和错误怎样传输。ResourceService 内部由哪些组件组成、怎样运行，由 `decision_cf27d39e39cd` 说明。

## 基本概念

| 名称 | 含义 |
| --- | --- |
| 访问者（actor） | 一次请求代表的 Portal 用户或 Resident，决定这次请求能发现、读取和管理哪些资源 |
| 资源 ID | 资源稳定不变的根身份，例如 `decision_1a2b3c4d5e6f`，不随标题和路径变化（`decision_4a9ba5dfada6`） |
| 资源地址 | 资源 ID，或资源 ID 加内部路径，例如 `workspace_1a2b3c4d5e6f/file/report.md` |
| 请求内容（payload） | 登记或修改提交的 JSON 对象，字段由资源类型的领域定义 |
| 领域提供器 | 某种资源类型接入 ResourceService 的实现，负责该类型的解析、正文读取、登记、修改或撤销登记 |
| 资源索引 | 各领域资源摘要组成的查询表，可以重新生成，不保存正文和业务最终状态（`decision_8dc6b3d03ca7`） |
| 权限系统 | 按当前权限模板生成的 P、A、R 三棵树和权限表，决定访问者对资源能否发现、读取和管理（decision_b820faf42218） |
| 索引确认 | 一次领域修改之后，资源索引已经反映这次修改。索引可能稍晚于已经成功的领域修改 |

本篇把登记、修改和撤销登记合称**变更**；资源类型自己定义的命令（例如 Paper 的参考文献提取、Project 的摘要保存）是各领域的具名指令，不经 ResourceService 的通用入口。

## 四种调用入口

| 入口 | 谁使用 | 访问者从哪里来 | 说明 |
| --- | --- | --- | --- |
| Python 方法 | ResourceService 进程内的代码，以及 `local` 模式下的测试和脚本 | 调用时传入的 `actor` | 直接调用 `ResourceService` 的同名方法 |
| Resource RPC | Portal Web、SocietyService、ExecutionService 等其他进程 | 请求中的签名认证信息 | 通过 Unix socket 调用同名方法，方法名为 `resource.<方法>` |
| Portal HTTP 读取接口 | 浏览器页面 | 登录 Session | `GET /api/resources/resolve`、`reference`、`content`、`capabilities`，以及 `/api/resource-index/query`、`suggest`、`status`、`resources/<ID>` |
| HATG ISA 资源指令 | Resident，以及页面上的修改操作 | 指令入口确认的调用者（`decision_898b8911a2ff`） | `SearchResources`、`ReadResource`、`RegisterResource`、`CreateKnowledgeFile` 等，由 ResourceService 执行（`decision_ad3e21094f14`） |

四种入口的传输格式和大小上限不同，同一个业务操作的参数含义、授权结果、返回内容和错误类别保持一致。

## 通用规则

- **访问者只来自认证入口。** RPC 请求的参数中不能再写 `actor`；服务端从签名认证信息中取得访问者。
- **只接受根 ID 的方法拒绝内部地址。** 同时收到 `resource_type` 时，类型必须与 ID 一致。
- **变更的请求内容必须是 JSON 对象。** - **领域提供器返回的记录保持原资源 ID。** 返回对象不能再用 `id` 或其他 `*_id` 字段表达第二个根身份。
- **认证、操作授权与领域约束分别履行职责。** ISA 按正式权限声明进入当前权限系统；ResourceService 门面要求认证的 User/Resident，领域继续校验存在性、版本和业务限制。不存在由 `test_lab` 等旧系统能力绕过当前方案的扩展；签名或 local 调用方式本身不授予业务权限（decision_b820faf42218）。
- **`capabilities` 描述类型安装了哪些能力，不授予权限。** 每次修改都重新检查当前权限和资源状态。

## 身份、健康与能力

### 身份和地址的纯函数

这些方法只解释传入的值，不读取领域状态，也不经过 RPC：

- `new_id(resource_type, existing_ids)` 生成一个不在给定集合中的候选资源 ID。
- `validate_id(...)` 校验 ID 并返回解析出的身份；`is_valid_id(...)` 做同样的校验，只返回是否有效。
- `parse_address(address)` 拆分资源地址。`portal_url_for_address(address)` 返回该地址在浏览器中的打开地址；类型没有页面入口或类型与 ID 不一致时返回空值（规则见 `decision_4a9ba5dfada6`）。

### `status()` / `resource.status`

**读取 ResourceService 的健康状态，不要求业务访问者；部署服务的 RPC 仍须认证。**

结果包含服务协议版本 `tfi.resource-service.v3`、当前构建 ID、实例名、预热状态（`ready`、`warming`、`warm_error`）、资源索引的健康摘要（记录数、运行中与等待中的适配器、每个适配器的最近检查、最近成功和错误）和通知总线的健康信息。客户端可以设置等待时间；socket 不存在、连接失败或超时时抛出 `ResourceServiceUnavailable`。

### `capabilities(resource_type)` / `resource.capabilities`

**读取一种资源类型安装了哪些能力。**

- 结果字段：`indexed`（资源索引是否收录）、`resolvable`、`readable`（能否读取正文）、`registerable`、`updatable`、`content_updatable`（能否修改正文）和 `unregisterable`。
- 类型未登记时是输入错误。

## 发现、解析与读取

### `query(**条件)` / `resource.query`

**从资源索引中查询当前访问者可以发现的资源摘要。**

| 参数 | 含义 | 默认值与范围 |
| --- | --- | --- |
| `q` | 关键词，或一个完整的资源地址 | 可选 |
| `resource_types` | 类型集合 | 可选 |
| `facets` | 记录必须同时具有的全部分类 | 可选 |
| `projects` | 与这些 Project 有交集 | 可选 |
| `statuses` | 精确状态 | 未提供时不返回 `deleted` 的记录 |
| `attribute_filters` | 属性值与给定集合有交集 | 可选 |
| `include_attributes` | 是否返回完整的 `attributes` | 默认 `false` |
| `limit`、`offset` | 分页 | `limit` 默认 50，范围 1–5000；`offset` 不小于 0 |

- `q` 能解析为资源地址时，先按当前访问者解析这个地址；解析成功后跳过关键词评分，其他条件照常生效。
- 查询等待相关适配器第一次生成完成；从未成功的适配器会立即触发一次生成，仍未完成时抛出 `ResourceServiceUnavailable`。
- 结果包含资源列表、`total`、`offset`、实际使用的 `limit` 和资源索引的更新时间。
- 查询的描述补齐、当前事实、动态筛选和结果隔离由 decision_8dc6b3d03ca7 定义；本方法只返回符合本次条件与访问边界的摘要，不返回权限快照。

### `suggest(actor, q, limit, resource_type)` / `resource.suggest`

**为全局搜索框返回候选资源。** 非空 `q` 只匹配资源 ID 和标题；`resource_type` 可选，在评分和权限计算之前缩小候选范围。结果 `resources` 中每项是当前访问者可以发现的资源摘要和匹配分数；空 `q` 返回空列表。结果没有总数和分页。候选处理与结果隔离遵守 decision_8dc6b3d03ca7 的查询边界。浏览器通过 `GET /api/resource-index/suggest` 调用。

### `get(resource_id, actor)` / `resource.get`

**按根 ID 读取资源摘要，优先使用类型所属领域的当前权威记录。**

- Resident、Lineage、Workspace 有协作描述时直接生成摘要，不等待索引；非 Workspace 协作类型再补齐当前领域事实。每次调用应用当前身份与私有性约束，返回记录不改写索引或推进适配器进度。
- Workspace 描述缺失时返回不存在，不能从旧索引恢复目录路径。Resident/Lineage 的历史记录在尚无描述时保留原索引读取契约；其他类型没有声明权威读取器时，使用所属适配器索引。索引路径只等待相关适配器就绪，不要求全量刷新。
- 业务功能通过 `resource.authoritative_records` 贡献“类型 → 权威读取器”映射。ResourceService 校验返回记录的 ID、类型并执行当前访问控制；所属读取器确认对象不存在时直接拒绝，不从陈旧索引恢复对象。Project 的权威查找和资源摘要格式化由基础 `project_resources` 贡献的 `project_resource_index` 持有，权威读取与索引适配共用该实现；核心提供器不导入上层功能模块。
- ID 与类型不一致为输入错误；不存在或私有对象不可见时可返回 `KeyError`，身份读取拒绝为 `PermissionError`，具体错误映射见下文。
- `get` 可返回已删除摘要供诊断；这不使对象重新活动。`resolve`、`reference` 和精确地址搜索仍按领域存在性规则拒绝已删除对象。

### `resolve(address, actor)` / `resource.resolve`

**把根地址或内部地址解析成领域对象，并检查读取权限。** ResourceService 按根类型选择解析器，统一结果格式后检查读取权限，成功时返回解析结果（格式 `tfi.resource_resolution.v2`，字段见 `decision_4a9ba5dfada6`）。没有解析器、对象不存在、根身份不一致或结果格式错误时明确失败。

### `reference(address, actor)` / `resource.reference`

**生成适合保存或放进上下文的简短引用。** 解析和授权成功后返回规范地址、根 ID、类型和标题，可以附带摘要、状态、版本、分类、打开地址、编辑提示和下载提示。地址指向内部对象时，优先显示内部对象的标题、摘要或文件名，同时保留根 ID 和完整地址。

### `list_files(address, actor, cursor?, limit=200)` / `resource.list_files`

分页列出目录的直接子项，返回 `entries` 与 `next_cursor`（末页空字符串）。正整数 `limit` 仅控制页大小，没有目录总数上限。排序和不透明键游标沿资源指令 decision_ad3e21094f14；按目录在前、名称 casefold、原名称排序，隐藏项在分页前排除。每页通过当前解析器重新核对权限、删除状态和绑定；同时保留 `ReadResource` 与 `ListResourceFiles` 的当前授权要求，不因新增读取端口绕过既有拒绝。

领域 Resolver 通过 `list_files` 回调提供分页，ResourceService 统一调用；服务端、transport 与签名 RPC 白名单均公开同名方法，访问者只来自签名认证。普通目录正文仍返回原目录结构，并在截断时给出能交给此方法续读的游标。游标绑定当前对象和目录身份，不是持久快照；不得跨对象、相对目录或替换后的目录身份复用。

### `read_content(address, actor, max_bytes)` / `resource.read_content`

**读取资源正文。** 解析与授权后调用该类型的正文读取函数，返回原始字节、`content_type` 和解析结果；类型没有正文读取函数时返回“不支持”。浏览器下载使用解析器给出的文件名。

- RPC 的 `max_bytes` 默认 4 MiB，限制在 1 字节到 200 MiB 之间。
- `ReadResource` 指令默认 `max_bytes` 为 4 MiB；正文更大时返回只限本人、有时效的下载地址（`decision_ad3e21094f14`）。

### `read_content_range(address, actor, start, end)` / `resource.read_content_range`

**读取正文的一个字节区间。** 领域解析器提供了区间读取函数时可用，用于大文件分段下载和浏览器的区间请求。

### 对象 ID 加相对路径

`resolve`、`reference`、`read_content` 与 `read_content_range` 的 `address` 同时接受合法字符串地址和对象文件引用：恰好一个 `workspace_id`、`repo_id` 或 `article_id`，加字符串 `relative_path`。空相对路径表示目录根，分隔符为 `/`，拒绝路径越界；先查根对象和权限，再读取当前位置下的文件。解析及引用结果携带稳定的 `file_reference`，目录移动后继续有效；不回退到旧绝对路径。区间读取保持原有 `start`、`end` 与正文传输契约。ISA 的参数和结果说明见 decision_ad3e21094f14，生命周期与失败类别见 decision_4aa13bc21e8e。

### 上传文件引用

`resolve`、`reference`、`open_content`、`read_content` 与 `read_content_range` 接受 `{"upload_id":"upload_<原24位句柄>"}`，或严格属于本实例的上传 URL（包含部署显式登记的 public_origin_aliases）。地址形态与 ISA 参数见 decision_ad3e21094f14；上传句柄不进入根资源解析、资源登记或索引，不生成新 ID。

上传领域统一负责活跃 User/Resident 身份、完成状态、清理登记和 no-follow 文件访问。上传内容对所有活跃认证身份可读；普通资源仍走原读取授权。解析与引用只读取元数据和文件状态，返回文件名、类型、大小、修改时间、`file_reference` 和 `content_url`；`open_content` 也只返回这份元数据，不公开可绕过逐次检查的真实路径。内容读取受 `max_bytes` 限制，区间读取使用 inclusive start/end；浏览器上传 HTTP 入口和资源 HTTP 入口共用 Range 与条件响应规则，每段重新检查身份、路径、大小和修改时间，发生变化即中止。

文件地址规则与活跃主体校验由 `management_portal.permission_system.access.file_access_policy` 的 policy 层实现统一维护，归资源访问模块所有；权限系统的上传入口、上传文件 provider 与 `resources.access.require_identity` 共用这一实现。普通资源的 `ResourceAccessPolicy` 仍执行原 PAR 授权。User 的有效性只通过 `IdentityStore.user_status(username)` 按主键读取当前状态，不缓存活跃状态，也不读取完整账号集合或凭据；不存在、停用或删除的 User 均拒绝。Resident 沿正式协作描述检查存在及未删除状态，认证读取不依赖账号管理、用户删除或权限管理入口。

策略层只识别规范上传句柄、相对上传 URL、本站正式内外 origin 及配置别名；环境覆盖按原优先级生效，外站地址、userinfo、变形路径、fragment 和非法 query 均拒绝。上传完成状态、待清理检查及 no-follow 文件读取仍由 `resources.upload_files` 负责，地址识别不直接打开文件。

## 协作资源

### 协作资源的同步

内部删除重放材料的隔离不能依赖格式标签来判定损坏。只有原身份和删除时间与公共投影、所属领域的真实删除事实一致，且没有认证回执、来源 memo 的指纹结构确实无效时，受控维护才可在原锁与完整前像条件下归档并隔离 memo。若指纹结构完整而原始 incoming 描述不可得，保留材料并报告缺证；不能把它与当前公共投影不相同当作损坏。维护保存原始材料、归档摘要和审计，保留墓碑与其他删除事实，不恢复证明、不释放身份复用，也不开放通用删除入口。

SocietyService 安装只读视图 `resident_deletion_facts`。ResourceService 按单个身份读取原始行和行版本，隔离操作在同一事务中对该行取得共享锁，遇到并发写入立即退出。视图使用调用方的数据库权限。发行只导出业务表中选中的记录。

Resident、Lineage 和工作区的关系由协作领域（SocietyService）保存。资源的读取权限由权限系统决定（decision_b820faf42218），ResourceService 的资源记录不保存 ACL 或可见范围；同步进来的协作描述同时更新对象在权限树上的位置。SocietyService 通过以下受信方法把协作对象同步到 ResourceService：

- `sync_collaboration_resource(s)` / `resource.collaboration.sync` 成组提交协作描述记录，每组只含 `descriptor`。资源 ID 在一批中不能重复；任一组无效时，整批在写入之前拒绝。已删除的对象只合并生命周期字段。内容相同的组不改写记录，写入成功后才通知资源索引。只有 SocietyService 的内部身份可以调用。活跃描述与当前领域事实不符，或当前领域写入者持有校验所需的行锁时，整批拒绝并返回 `ResourceOperationError`，领域码为 `resource.canonical_projection_conflict`、HTTP 409；调用方重读当前事实后才可有限重试，不能原样重放旧快照。该冲突使用现有 `resource_operation_error` RPC 封套，不另增传输异常类别。
- `workspace_id_for_path(path, preferred_id)` / `resource.collaboration.workspace_id_for_path` 为规范路径返回工作区 ID：已绑定的路径返回现有 ID；尚未绑定时使用 `preferred_id` 或分配新 ID。两次绑定几乎同时发生时，同一路径可能登记出多个工作区 ID：`preferred_id` 是其中之一时返回它，否则返回按字典序最小的那个，此后的绑定都落到同一个 ID 上。

## 登记、修改与撤销登记

### 提供者的字段契约与校验

实际 mutation 提供者通过 `register_contract`、`update_contract` 声明自己接受的字段对象，分别对应已装配的 register/update 回调。声明由各领域所有，ResourceService 不复制各资源的字段表。存在回调而缺少契约时，装配失败；不以任意对象作为兼容兜底。装配时校验整批 schema，并保存独立 JSON 快照，整批无效不会部分替换提供者。

统一校验器使用 JSON Schema Draft 2020-12 和严格整数语义，拒绝非有限 JSON 数值，只接受本地引用；不强制转换输入、不注入默认值。对外类型发现返回这份快照的副本。登记在原身份、类型政策与内部保留字段校验后、预留 ID 前校验输入；修改在版本前提合并后、内容变更捕获及领域调用前校验。权限、CAS、路径和业务规则仍由原领域负责。

校验失败为 `ResourceMutationValidationError`（ResourceOperationError，`invalid_argument`、HTTP 400、未提交），详情含 `resource_type`、`operation`、`errors`。错误列表按字段路径稳定排列，逐项给出路径、schema 路径、违反的关键字、期望约束与实际类型；不带输入值、正文或凭证。ISA 归一化为 `instruction.invalid_arguments` 并保留详情，HTTP/RPC 沿原错误封套传递。

唯一的兼容写入模式是 Report 登记契约中显式的 `x-resource-mode: legacy-replay-only` 分支。它要求原操作键并只查原登记账本，不分配新身份；原领域进一步核实已提交对象和当前访问权。完成标志本身不足以证明原 Report 存在，不接受用业务 origin_key 冒充操作键。其他类型的声明和更新不得借此跳过校验。

### `register(...)` / `resource.register`

**按资源类型登记一个新资源。**

- 参数：`resource_type`、`payload`，可选的 `automatic`、`wait_for_index`、`index_timeout`（默认 15 秒）。
- `payload` 必须是对象，不能包含内部字段 `registration_key`。
- 权限：ISA 的 RegisterResource 按拟放置位置要求 contributor；CreateProject 等专用指令依各自正式声明授权，不使用旧的 `project.create` 系统能力。普通门面登记校验认证身份；`automatic=true` 只供受信的自动登记任务使用，跳过该身份检查，不是对外授权入口（decision_36f46b395d8e）。
- 由服务分配 ID 的类型（知识条目、Experiment、工作台）先由登记账本保留 ID，其他类型由领域自己生成 ID（`decision_cf27d39e39cd`）。
- 领域返回的记录必须包含类型匹配的规范 ID。核对通过后，ResourceService 为新资源建立授权记录，调用所属适配器同步生成并持久化这一条索引摘要，完成后才返回成功；无需等待串行刷新队列或扫描全量资源。
- 结果中的 `created` 只说明领域文件是否新建。

### `update(...)` / `resource.update`

**修改一个已存在资源的正文或元数据。**

- 参数：`resource_id`、`payload`，可选的 `resource_type`（必须与 ID 一致）、`wait_for_index`、`index_timeout`。
- 权限：UpdateResource 按正式声明要求目标资源的 contributor；专用 Project、Resident 或 Lineage 指令依其各自声明授权。门面校验认证身份，领域保留业务约束，不存在通用的 Resident 全局管理旁路。
- 领域返回的记录不能改变资源 ID。领域提交并同步授权后，所属适配器读取当前单对象来源，持久化摘要后返回；不等待后台刷新队列。
- 领域抛出 `ResourceVersionConflict` 时，错误中保留调用方提交的版本 `expected_version` 和当前版本 `current_version`，调用方据此重新读取、合并后再提交。

Workspace 名称更新只接受非空 `title` 与必填 `expected_version`，令牌原样取自 `ResolveResource.result.resource.version`；原子鉴权、行锁 CAS、返回版本与错误合同统一见 decision_8838269736d3「名称更新与版本冲突」。类型是否可更新从 GetResourceType 的顶层 `updatable` 读取。

### `unregister(...)` / `resource.unregister`

**结束一个资源的登记。**

- 权限：UnregisterResource 的正式声明要求目标资源的 admin；领域删除适配器仍履行自己的业务约束。
- 领域决定对象是软删除、物理删除还是只取消登记。
- 目录注销与后台清理的提交、失败重试按《目录与路径协议》（decision_4aa13bc21e8e）处理；登记释放后发送 `deleted` 变化通知。目录登记存储首次调用注销时也先初始化自身结构，再写入删除墓碑，不依赖先前读取或登记预热。

### 变更的索引确认

- **登记、修改和注销成功即确认单对象投影。** 所属适配器在返回前同步持久化该对象的摘要或删除。CreateWorkspace 与协作描述同步同样按单对象提交，不等待串行扫描队列。接口保留的 `wait_for_index` 与 `index_timeout` 参数不降低这项成功条件；显式刷新仍按自己的批次等待契约执行。
- **投影失败明确报告领域已提交。** 返回提交后错误，包含 `domain_committed: true` 与 `stage: index_projection`，不能返回成功并附带“索引未确认”来代替投影。
- **保留当前授权与并发语义。** 单对象更新仍按真实调用者鉴权、检查领域版本，再同步权限与索引。同资源更新在 ResourceService 的单对象变更作用域内，从领域提交到索引持久化串行；注销按下述领域归属划分串行范围。旧完整扫描和增量扫描不能覆盖晚于其开始时间的单对象结果。
- **本地注销在同一作用域完成提交与投影。** 本地适配器沿用 ResourceService 的单对象变更作用域，将领域删除、提交后的登记清理、授权同步和索引持久化串行完成，不因跨服务注销的分工而缩短本地串行边界。
- **跨服务注销由领域拥有删除串行边界。** 类型提供器以 `owner_managed_unregistration` 声明领域 owner 负责串行删除；这是受信提供器的职责声明，不是调用方可用来跳过授权或并发约束的请求参数。ResourceService 调用领域删除 RPC 时，不持有会被领域回调再次取得的单对象变更或投影锁，允许领域从另一请求线程同步回传删除墓碑。领域调用返回后，ResourceService 在该资源的单对象作用域内完成登记清理、授权同步和最终索引确认。领域删除及其回调不代替这次最终确认，成功回执仍要求索引删除结果已持久化；确认失败沿用领域已提交的错误合同，不返回未确认的成功。
- **调用方遇到提交后错误时保留资源 ID 并重新读取。** 领域事实可能已提交，不能盲目再次创建对象；成功结果可立即用于查询、解析及读取。

### 正文修改记录

Resident 在一次执行中修改资源正文时，ResourceService 为每次实际写入保存一条修改记录，供这次执行的对话和审查查看（`decision_f560803947c6`）。

- **执行 ID 随请求传入。** Harness 工具入口直接带上当前执行的 ID；命令行客户端读取 `PORTAL_EXECUTION_ID`，只读取规范环境名，并通过既有请求头 `X-Portal-Execution-ID` 发送。执行 ID 只用来归属修改记录，不增加任何权限。
- **写入前核对执行。** ResourceService 向 ExecutionService 查询这个执行：执行属于当前访问者并且仍在运行时，才记录这次修改。
- **记录内容。** 每条记录的格式为 `tfi.resource-content-change.v1`，包含 `change_id`、`resource_id`、`address`、`path`、`actor`、`execution_id`、`created_at`，以及修改前后的快照；快照保存原文、内容的 sha256 和领域版本。记录在领域修改锁内、写入成功后立即保存，按实际写入顺序排列。
- **已接入的写入。** 知识条目正文与附件、Skill 文本、Experiment 文档。正文没有变化的写入不生成记录。登记、撤销登记、没有执行 ID 的写入和元数据动作不生成记录。
- **记录失败不影响写入结果。** 执行不属于当前访问者、执行已经结束，或正文已写入而记录保存失败时，写入照常成功，结果带 `change_recording: {status: unconfirmed, reason}`，`reason` 分别为 `execution_actor_mismatch`、`execution_not_running`、`receipt_failed`。文件写入和记录保存不在同一个事务中，崩溃造成的缺失不会事后补造。
- **读取记录。** `execution_content_changes(execution_id, actor)` / `resource.execution_content_changes` 返回这位访问者在该执行中产生的记录；知道别人的执行 ID 也读不到别人的记录。SocietyService 在执行结束后用它生成对话中的资源修改片段。

## 领域动作

ResourceService 没有通用的动作入口，也没有动作提供器。资源专用操作是具名指令，指令声明给出参数和权限要求，由所属领域的处理函数执行；领域继续履行自身约束。不维护一套 viewer/contributor/admin 的旧 operation 映射，也不能以名称后缀推导授权。ISA 声明与有效能力的关系见 decision_355ed742bca5。

- 具名指令的请求字段、幂等规则和结果结构由领域定义。
- 指令不自动发送变化通知，会改变状态的操作由所属领域通知自己的索引。

### 资源目录 HTTP 身份边界

资源目录查询、建议、详情、索引状态、服务状态与已保存语义检索的 HTTP 入口接受正式登录 User 或通过当前 Lineage 身份核验的 Resident，与资源正文入口使用同一公共鉴权 owner。路由把已认证 actor 原样交给查询及语义检索领域；列表按该主体的资源权限过滤，详情和保存检索的读取、创建、刷新、删除继续履行各自领域授权。不得在配套请求中退回仅 Cookie 身份或空 actor。

索引刷新 HTTP 入口同样要求已认证主体，由 Portal 服务提交既有受信索引控制请求。它只重建索引，不授予资源访问权，不修改来源资源或权限；之后的查询仍按原主体过滤。没有凭据返回 401，身份关系或领域授权拒绝返回 403。页面文档与配套 API 分别核验，不能只验证文档成功便认定页面可用。

## 资源索引控制

以下方法供受信的 Portal 服务使用：

- **`refresh(adapters, path, wait, timeout)`** 排队刷新资源索引：给出 `adapters` 时只刷新这些适配器，给出 `path` 时刷新负责该路径的适配器，两者都没有时刷新全部；找不到负责该路径的适配器时抛出 `ValueError`。`wait=true` 时等待刷新完成，超时不会取消已经排队的刷新。
- **`projection_state(adapter)`** 返回一个适配器的刷新进度，包括版本代次、最近检查和最近成功时间；适配器不存在时报错。
- **`notify_source_changed(path, resource_id, resource_type, kind, wait, timeout)`** 发送领域变化通知，`kind` 为 `created`、`updated`、`deleted`、`moved` 或 `unknown`。通知或等待失败不会撤回之前的领域修改。

### 领域索引表示贡献

`resource.index_formatters` 以 `{resource_type: (domain_record) -> index_record}` 登记领域的索引表示。每种资源类型只有一个格式化 owner；重复 owner 明确拒绝。核心适配器在读取领域记录前解析该贡献，格式化逻辑由领域持有。Project 的权威读取与索引投影共同使用 `project_resource_index.index_record`，核心适配器不直接导入该领域模块。

Project 格式化贡献缺失时，适配器不声明 Project 类型或 registry collection，不读取 Project 领域；全扫描返回空记录，增量扫描删除既有 Project 索引投影，显式投影调用报告贡献未安装。缺失或不可用的权威读取贡献不能由旧索引恢复 Project 对象。正常登记时保留原单对象索引确认及权威读取合同。

基础 Project 资源通过 `project_resources` 贡献登记，与 `projects` 的展示及研究地图入口分开。关闭 Projects 展示或从发行功能集合中排除展示入口，不删除基础 Project 资源贡献，也不改变资源权限。贡献来自当前进程加载的功能声明，正式发行裁剪通过 `FEATURES` 完成；此协议不增加根据 Dev `config/distribution.json` 动态禁用资源的规则。安装集合变更由正式服务加载后生效。

## 一次变更怎样完成

```text
认证入口确认访问者
  → ResourceService 核对身份、类型与权限
  → 领域提供器提交领域修改
  → ResourceService 核对返回的根身份，同步授权记录
  → 所属适配器同步投影或删除单条摘要，持久化后返回
```

领域修改先于索引确认，因为正文和业务状态属于领域，索引只是可以重建的摘要。登记、修改和注销都在同一请求内完成单对象索引投影；投影失败保留领域已提交的事实并报告提交后错误，后台刷新和周期核对继续用于恢复。

领域提交之后的步骤（核对返回记录、释放登记账本中的 ID、同步授权记录、单对象索引投影）抛出异常时，`register`、`update`、`unregister` 统一抛出 `ResourceOperationError("resource.mutation_post_commit_failed", ..., 500)`。`details` 包含 `domain_committed: true`、`resource_id`、`resource_type`、`mutation`（`create`、`update`、`delete`）、失败步骤 `stage`（`mutation_result`、`registration_cleanup`、`authorization_sync`、`index_projection`）和原因 `cause`。通过指令调用时结果的 `commit_state` 为 `committed`，不可原样重试；调用方重新读取资源确认当前状态。

## Resource RPC 协议

### 请求与响应

请求与响应封套、请求 ID 匹配和跨进程错误表示遵循 decision_96a887d83e8a。本篇只定义 ResourceService 的正文传输、等待时间及领域错误映射。
- **读取正文**（`resource.read_content`、`resource.read_content_range`）先返回一行描述（长度、内容类型和解析结果），再发送该长度的字节。字节不足、长度非法或连接中断时抛出 `ResourceServiceUnavailable`，不把部分字节当作完整内容。
- 同一个 socket 还提供 HATG 指令方法 `instruction.execute`（`decision_96a887d83e8a`）和授权系统的方法。

### 签名认证

所有部署服务请求的共享认证、密钥安全、nonce 与重放规则，以 decision_96a887d83e8a 为唯一权威。ResourceService 的带访问者方法从签名取得 actor，拒绝在 params 重报；没有业务访问者的控制请求也须由受信服务签名。

签名格式及精确校验也遵循上述 RPC 规范，ResourceService 不另定义一套认证格式。

### 客户端等待时间

客户端对普通请求默认等待 30 秒；需要等待资源索引首次生成的读取（解析、引用、查询、建议、详情）至少等待 105 秒（90 秒就绪等待加 15 秒余量）；读取正文、打开正文和区间读取至少等待 180 秒。`wait_for_index` 和带等待的 `refresh` 会在请求的等待时间上再加 15 秒余量。

等待时间只决定客户端何时停止等待，不会取消服务端的执行。修改请求超时或断线后，调用方重新读取资源的当前状态，不能据此认为修改没有发生。

## 错误

### 错误码

ResourceService 的错误模块统一负责错误的编码、跨进程还原和 HTTP 状态。领域提供器、Python 方法、RPC 和 HTTP 接口共用下表：

| code | Python 异常 | HTTP | details |
| --- | --- | --- | --- |
| `git_checkout_required` | `GitCheckoutRequired` | 409 | 规范化的绝对路径 `path`、`can_initialize_git: true` |
| `resource_version_conflict` | `ResourceVersionConflict` | 409 | `expected_version`、`current_version` |
| `file_exists` | `FileExistsError` | 409 | 原异常带有系统错误信息时，保留 `errno`、`strerror`、`filename`、`filename2` |
| `file_not_found` | `FileNotFoundError` | 404 | 同上 |
| `resource_not_found` | `KeyError` | 404 | 空对象 |
| `permission_denied` | `PermissionError` | 403 | 系统异常附带路径时保留其错误信息 |
| `invalid_argument` | `ValueError` | 400 | 空对象 |
| `resource_service_unavailable` | `ResourceServiceUnavailable` | 503 | 空对象 |
| `resource_operation_error` | `ResourceOperationError` | 由错误自带的 `http_status` 决定 | 领域的 `code`、`http_status` 和领域 `details` |
| `internal_error` | `RuntimeError` 及其他异常 | 500 | 空对象 |

- **领域错误使用 `ResourceOperationError`。** 领域可以直接抛出 `ResourceOperationError(code, message, status, details=...)`，或让自己的异常继承它。领域决定拒绝原因和领域错误码，错误模块负责传输和 HTTP 状态；新增领域错误不需要修改错误模块。跨进程时它使用固定的 `resource_operation_error` 格式，`details` 中保存非空的领域 `code`、400–599 的整数 `http_status` 和对象形式的领域 `details`。客户端只还原 `ResourceOperationError` 本身，字段缺失或非法时还原为 `RuntimeError`。
- **跨进程还原只认公开的错误码。** 未知错误码或缺少必要字段的错误一律还原为 `RuntimeError`，也不采用其中的重试提示。socket 连接失败、超时、非法 JSON、响应 ID 不匹配和正文字节不足统一转换为 `ResourceServiceUnavailable`。领域异常在网络异常处理范围之外还原，因此远端的 `FileExistsError` 等文件错误保持原有含义。

### HTTP 接口中的错误

HTTP 接口返回上表中的状态码和 `{error, code, details}`：

- `git_checkout_required` 和 `resource_version_conflict` 同时把 `details` 中的字段放到顶层，例如 `path`、`can_initialize_git`、`expected_version`、`current_version`。
- 服务不可用时另外返回可读的 `detail` 和 `retryable: true`。这个提示说明可以稍后再读，不代表可以自动重发修改请求。其他错误不附带可重试标记。
- 工作台的专用 HTTP 接口复用同一套映射，例如 `projection.conflict` 返回 409，`projection.not_found` 返回 404。

### 指令中的错误

通过 HATG 资源指令调用时，ResourceService 的错误转换为指令错误码（`decision_898b8911a2ff`）：

| ResourceService 错误 | 指令错误码 |
| --- | --- |
| `permission_denied` | `instruction.forbidden` |
| `resource_not_found`、`file_not_found` | `instruction.not_found` |
| `file_exists` | `instruction.conflict` |
| `invalid_argument` | `instruction.invalid_arguments` |
| `git_checkout_required` | `instruction.conflict`，`details` 中含 `reason: git_checkout_required`、`path`、`can_initialize_git` |
| `resource_version_conflict` | `instruction.version_conflict`，`details` 中含 `expected_version` 与 `current_version` |
| 服务不可用 | `instruction.owner_unavailable` |

Repo 登记遇到目录还不是 Git 仓库时，调用方可以提示用户选择初始化；在请求中加入 `initialize_git: true` 后重试才会初始化并登记，第一次返回的冲突没有修改目录（`decision_b0997bc3a922`）。

## 状态归属

| 状态 | 保存者 | ResourceService 的角色 |
| --- | --- | --- |
| 资源正文与业务状态 | 领域 | 调用领域并核对结果 |
| 服务分配的登记 ID | 登记账本 | 保留、使用和释放 |
| 查询摘要与适配器进度 | 资源索引 | 查询、刷新和等待确认 |
| 权限树、权限表与临时凭证 | 权限系统（schema `permission`） | 登记、修改、删除时同步对象位置；经权限端口检查访问者的能力 |
| 正文修改记录 | 修改记录表 | 在写入时保存，按执行读取 |
| 登录 Session、Resident 令牌 | 各认证入口 | 接收认证入口确认的访问者 |

新增一种资源类型时，领域登记类型、解析器或索引适配器、变更提供器；通用的读取和修改直接使用 ResourceService，不在每个处理函数中另写权限判断。要让指令对这种类型的资源要求等级，模板的 R 树要为它声明位置（所属对象类型由 `permission_system/scheme/vocabulary.py` 给出，未声明的类型挂在默认节点下），并在指令映射中写明哪个参数要求哪个等级（decision_b820faf42218、decision_600ae27b0538）。

### Workspace 注销适配

Workspace 支持 `UnregisterResource(resource_id=workspace_id)`，要求目标 Workspace 的 `@admin`；类型能力 `unregisterable=true`，不开放通用 RegisterResource。Workspace 注销的绑定与嵌套登记处理按《目录与路径协议》（decision_4aa13bc21e8e）处理。无权限返回 `instruction.forbidden`，个人 AMA 的私有边界仍先行适用。

Workspace 注销的来源、区域内外目录与嵌套登记范围按《目录与路径协议》（decision_4aa13bc21e8e）处理。注销写入 deleted_at/deleted_by 并推进 updated_at，已删除身份不得复活；目录已不存在时只注销登记。不能用此入口删除区域根目录，也不沿子符号链接删除外部文件。

Workspace 注销提交、后台文件清理、持久重试与进度回执按《目录与路径协议》（decision_4aa13bc21e8e）处理。提交前在事务中仅锁定精确目标活态行并重新鉴权，不锁整张 Workspace 表；范围与依赖由领域权威记录取得，不以搜索索引判断；提交后的索引确认继续使用通用 ResourceService 回执。
