---
kb_id: decision_4527448ad07f
type: decision
project: AI员工
created_at: '2026-09-28'
version:
  number: 82
  created_at: "2026-09-28T10:45:00Z"
  created_by:
    user: "weihao"
    agent: "resident_2a1fc6cd272d"
  updated_at: "2026-12-01T03:17:22Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/shared/runtime_capacity.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/web_isa.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/hatg/catalog/environment.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_isa_g7_audit.py
  - /opt/tfi/the-fourth-institute-dev/code/scripts/tfi_dev.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/notice_board/test_portal_web_isa_environment.py
  - /opt/tfi/the-fourth-institute-dev/code/scripts/portal_services
  - /opt/tfi/the-fourth-institute-dev/code/scripts/tfi_development_runtime.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/views/agent_status_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/chat/completion_service.py
  related:
  - decision_8ac0b5a6c0e5
  - decision_fc26f883773d
  - decision_4dea0db1f45a
  - decision_898b8911a2ff
  - decision_08bb2d9141f9
  - decision_ab9880dc4c9d
  - decision_37f98f8fcb4b
  - decision_99bb5dc0f96b
  - decision_ed57c4ad1001
  - decision_6c2f91a7d84e
  - decision_fd760e898f9a
  - decision_b820faf42218
  supersedes: []
  derived_from:
  - decision_898b8911a2ff
  - thinking_ca8f397a47de
---
# HATG ISA：运行环境指令

运行环境指令管理 AI 社会运行所依赖的环境：查看 Portal 各服务的状态、请求重启、把 Dev 代码发布到 Release，查看 GPU 与磁盘等设备的状态，查看执行账号的额度与用量并调整调度设置，以及登记和调用普通模型接口。所有指令共同遵守的调用格式、执行流程和错误语义见 decision_898b8911a2ff。

## 操作的对象

- **Portal 服务**：Portal 的 Dev 与 Release 两个部署，以及每个实例中的组件：Web、ResourceService、ExecutionService、ExecutionWorker 与 SocietyService。发布与激活见 decision_08bb2d9141f9 与 decision_ab9880dc4c9d，重启与恢复编排见 decision_37f98f8fcb4b，运行状态与服务健康见 decision_99bb5dc0f96b。
- **设备**：Portal 监控的 GPU 与磁盘。设备本身是登记资源，登记和修改使用资源指令（decision_ad3e21094f14）；本类读取设备的运行状态，并为 Portal 管理员打开 Portal 主机或 Device 的 Terminal。状态的采集与展示见 decision_ed57c4ad1001。
- **执行设置**：由 ExecutionService 保存的全系统设置，包括模型请求计时开关；仅管理员可读取或修改。
- **执行账号**：Resident 调用模型时使用的 Provider 账号，例如各个 Codex 账号。每个账号有额度窗口、余额或可用性、调度设置（最大并发、两次派发之间的随机间隔、关闭接单的额度阈值）以及绑定在它上面的 Resident。额度与调度见 decision_4dea0db1f45a 和 decision_8ac0b5a6c0e5。
- **用量**：执行过程中记录的 token 用量，按 Resident、Lineage、账号和时间归因。统计口径见 decision_fc26f883773d。
- **模型接口**：LLM API Registry 中登记的普通模型 HTTP 接口，包括地址、默认模型、超时、密钥文件引用，以及它为 Agent Harness 提供的协议。一次调用以消息列表为输入、以完整回答为输出，不建立会话。见 decision_6c2f91a7d84e。

## 指令一览

| 指令 | 改变状态 | 作用 | 默认方案要求 |
| --- | --- | --- | --- |
| `GetExecutionSettings` | 否 | 管理员读取全系统执行设置 | 对“共享”有 @admin |
| `UpdateExecutionSettings` | 是 | 管理员修改全系统执行设置：请求时间记录和 Harness 记录通过系统 Event 开关，另有 Harness 保留天数；至少提供一项。 | 对“共享”有 @admin |
| `GetPortalOperationBinding` | 否 | 读取已安装运维操作对应的脚本绑定 | 入口免检；调用者须能对绑定的 Lineage 执行 RunScript |
| `GetPortalStatus` | 否 | 读取 Portal 实例与组件的运行状态 | 对“共享”有 @viewer |
| `GetRuntimeCapacity` | 否 | 读取数据库连接、主机磁盘和执行队列的容量快照 | 对“共享”有 @viewer |
| `RestartPortal` | 是 | 重启 Portal 实例或其中的组件 | 对“Portal 运维”有 @admin |
| `GetDeviceStatus` | 否 | 读取 GPU 或磁盘状态 | 对“共享”有 @viewer |
| `CreateTerminal` | 是 | 为调用者打开 Portal 主机 shell 或 Device 的 SSH 终端 | 对“共享”有 @admin |
| `ListModelApis` | 否 | 列出已登记的模型接口 | 对“共享”有 @viewer |
| `CreateModelApi` | 是 | 登记一个模型接口 | 免检；登记人为新接入的管理者 |
| `UpdateModelApi` | 是 | 修改一个模型接口的登记 | 对模型 API 所属的 AI 接入有 @admin |
| `DeleteModelApi` | 是 | 删除一个模型接口的登记 | 对模型 API 所属的 AI 接入有 @admin |
| `CompleteChat` | 是 | 调用一次模型接口生成文本 | 对模型 API 所属的 AI 接入有 @use_backend |
| `CheckModelApi` | 是 | 检测模型接口为 Agent Harness 提供哪些协议 | 临时接口免检；提供已登记的 api_id 时还需对该 AI 接入有 @admin |
| `ListProviderAccounts` | 否 | 读取执行账号的额度、余额和调度设置 | 对“共享”有 @viewer |
| `UpdateProviderAccount` | 是 | 修改一个执行账号的调度设置 | 对执行账号所属的 AI 接入有 @admin |
| `GetProviderAccountSetup` | 否 | 读取运行环境、授权、模型与声明能力 | 对执行账号所属的 AI 接入有 @use_backend |
| `GetProviderAccountConfiguration` | 否 | 读取 Provider 声明的账号原生配置摘要与版本；声明支持时按需检查定义的持久会话引用 | 对执行账号所属的 AI 接入有 @admin |
| `UpdateProviderAccountConfiguration` | 是 | 按 Provider 声明的原生配置 schema 条件更新账号配置，不重启或改写已有会话 | 对执行账号所属的 AI 接入有 @admin |
| `CheckProviderAccount` | 是 | 通过 ExecutionService 提交最小模型回复测试 | 对执行账号所属的 AI 接入有 @use_backend |
| `GetProviderAccountCheck` | 否 | 读取测试结果与配置有效性 | 对执行账号所属的 AI 接入有 @use_backend |
| `ListProviders` | 否 | 列出 Provider、账号种类、能力与运行时状态 | 对“共享”有 @viewer |
| `RegisterProviderAccount` | 是 | 登记执行账号并创建 Provider 目录与服务 | 免检；登记人为新接入的管理者 |
| `UpdateProviderAccountRegistration` | 是 | 修改执行账号的登记 | 对执行账号所属的 AI 接入有 @admin |
| `DeleteProviderAccount` | 是 | 删除空闲账号及其主机目录与服务实例 | 对执行账号所属的 AI 接入有 @admin |
| `CreateProviderAccountLogin` | 是 | 打开订阅账号的登录会话 | 对执行账号所属的 AI 接入有 @admin |
| `UpdateProviderAccountLogin` | 是 | 向已有的登录会话提交登录流程回填的一次性授权材料 | 对执行账号所属的 AI 接入有 @admin |
| `GetProviderAccountLogin` | 否 | 读取登录会话与账号认证状态 | 对执行账号所属的 AI 接入有 @admin |
| `CancelProviderAccountLogin` | 是 | 取消订阅账号登录并结束登录进程 | 对执行账号所属的 AI 接入有 @admin |
| `ListBackendRoles` | 否 | 读取 Backend 角色映射 | 对“共享”有 @viewer |
| `UpdateBackendRole` | 是 | 设置一个 Backend 角色指向的账号、模型与推理强度 | 对“共享”有 @admin |
| `GetUsage` | 否 | 读取 token 用量统计 | 对“共享”有 @viewer |
| `GetProviderUsageEvents` | 否 | 分页读取脱敏的 Provider 用量与额度观察 | 对执行账号所属的 AI 接入有 @use_backend |
| `BrowseProviderAccountDirectories` | 否 | 分页选择本机账号目录，沿用账号注册权限。 | 对“共享”有 @admin；按 RegisterProviderAccount 的实际授权核验 |
| `DiscoverProviderAccountDirectories` | 否 | 查找指定 Provider 的本机订阅目录，沿用账号注册权限。 | 对“共享”有 @admin；按 RegisterProviderAccount 的实际授权核验 |
| `GetAccountResidentOverview` | 否 | 读取单个执行或 Model API 账户上的 Resident 摘要。 | 免检；核验同源网页登录与领域权限 |
| `GetActiveAgentOverview` | 否 | 读取当前用户可见的活跃执行。 | 免检；核验同源网页登录与领域权限 |
| `GetAgentStatusSummary` | 否 | 读取当前调用者的代理状态摘要。 | 免检；核验页面主体与领域权限 |
| `GetAgentUsageSummary` | 否 | 读取当前用户的用量汇总，可显式刷新。 | 免检；核验同源网页登录与领域权限 |
| `GetKnowledgeTagsBinding` | 否 | 读取知识标签资源及更新能力，沿用共享资源权限。 | 对“共享”有 @viewer；登录用户须具备共享知识标签的读取权限 |
| `GetPortalAccessControl` | 否 | 读取管理页的账号控制及审计摘要，限网页登录管理员或获授权的用户管理者。 | 对“共享”有 @admin；登录管理员或具有 CreateUser 权限的用户 |
| `GetPortalDataDirectories` | 否 | 读取本实例的数据区域和固定目录，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `GetPortalFeatureSwitch` | 否 | 读取具名 Portal 功能开关，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `GetPortalInstanceOperation` | 否 | 读取本实例最新控制任务，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `GetPortalNetworkSettings` | 否 | 读取本实例监听信息和代理设置，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `GetPortalWallScheduling` | 否 | 读取 WALL 调度状态，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `GetScheduledTriggerOverview` | 否 | 读取计划与触发执行的状态。 | 免检；核验同源网页登录与领域权限 |
| `ListPortalInstances` | 否 | 读取实例与控制任务列表，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `MeasurePortalDataDirectory` | 否 | 测量清单中具名数据目录的用量，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `RefreshAgentStatusSummary` | 否 | 立即刷新当前用户的代理状态摘要。 | 免检；核验同源网页登录与领域权限 |
| `SetPortalFeatureSwitch` | 是 | 修改具名 Portal 功能开关，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `SetPortalWallScheduling` | 是 | 切换 WALL 调度，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `SubmitPortalDataAreaMove` | 是 | 受理本实例数据区域移动任务，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `SubmitPortalInstanceAction` | 是 | 受理实例启动或停止任务，限网页登录管理员。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |
| `UpdatePortalNetworkProxy` | 是 | 按版本保存代理设置，限网页登录管理员。null 恢复继承。 | 对“Portal 运维”有 @admin；仅限登录的 Portal 管理员 |

## 全系统执行设置

执行设置由 ExecutionService 保存本地投影并执行。`GetExecutionSettings` 属于 execution owner，`UpdateExecutionSettings` 属于 lineage owner，将修改路由到已安装的 Event 开关。两条指令按启用权限方案判定，默认方案要求“共享”上的 `@admin`；`SetPermissionSystemEnabled` 的权限与权限系统关闭时的边界见 decision_b820faf42218。

### `GetExecutionSettings`

**读取全系统执行设置。**

- 参数：无。
- 结果：`settings`，包含 `model_request_timing_enabled`、`harness_recording_enabled`、`permission_system_enabled` 三个布尔值和 `harness_retention_days`。

### `UpdateExecutionSettings`

**修改模型请求时间记录或 Harness 运行证据记录开关。**

- 参数：`model_request_timing_enabled`、`harness_recording_enabled`，可选布尔值；`harness_retention_days`，可选整数（21–365，默认 30），Harness 证据、调用记录和未被引用的产物的保留天数。至少提供一个。
- 结果：保存后的 `settings`。开启权限系统时另有 `reconciled`：本次重建权限实例的报告。
- 权限系统开关不经过 Event：关闭后各服务在 3 秒内改用开放实现、不再加载权限代码；开启前，在开关仍关闭时由 ResourceService 按当前模板和全部现有对象重建权限实例（创建者、Family steward、聊天室成员等规则表项随之展开），再写入开关。规则见 decision_b820faf42218。
- 已安装流程以 Event runtime.paused 为真值：请求计时绑定 Portal System 的 `system:request-timing:enabled`，Harness 记录绑定系统演化的 `system:harness-recording:enabled`。修改设置调用同一 SetComponentPaused 实现，并在返回前更新 Execution 本地投影。删除已绑定 Event 后投影关闭，再修改设置返回 conflict，要求恢复图；未安装过的功能兼容原设置写入。
- 计时使用旁路观察，关闭停止后续时间记录，不改变 Provider 请求路径，不终止在途请求。Harness 关闭停止新增运行证据，重开不补写暂停期间排队证据，已有历史及显式质量评审保留。

## Portal 服务

Portal 服务指令由 Portal Web 执行。Dev 与 Release 两个部署各有自己的 Portal Web，调用发给哪个实例，就由哪个实例执行。

### `GetPortalOperationBinding`

参数 `operation` 为站点支持的运维操作名称。Web 属主按当前身份核验对绑定的 `RunScript` 的权限，返回 `lineage_id`、`path`、`runtime` 和空的 `arguments`。未知操作返回 404，站点未配置或脚本未安装返回 503，缺少该 Lineage 的运行权限返回 403。调用者显式提交 `RunScript` 后才启动脚本。

### `GetPortalStatus`

**读取 Portal 实例与各组件的运行状态。**

- 参数：`deployment`（可选，`dev` 或 `release`；省略时读取全部部署）。
- 结果：`instances`，每个实例一项，经配对运行时读取该实例 Web 的 `/api/health`：`ok` 与 `runtime_ok`（Web 可连接且报告的实例名一致）、`web`（健康接口内容，含构建标识、启动时间以及 ExecutionService 与 SocietyService 健康）、`source`（该实例 Web 运行的源码目录）、`shared_source` 与 `shared_services`（共享后台服务的源码目录和单元名）；某个实例读取失败时该项为 `ok: false` 和错误。该查询展示当前运行状态；发布激活的结果记录在激活 receipt 与 `runtime/development-activation.json` 中，重启失败的详情记录在执行重启的单元日志中（decision_99bb5dc0f96b）。

### `GetRuntimeCapacity`

**读取用于运行容量预警的独立容量观察。** 指令由 Portal Web 执行，可选 `include_disks`（boolean，默认 true）；设为 false 时跳过磁盘采样，`disks.status=skipped`。沿正式 ISA 的身份与权限检查；不启动模型、刷新 Provider 额度或改变调度配置。

结果为 `capacity`，新输出 schema 是 `tfi.runtime-capacity.v1`；读取方只接受该精确格式，`observed_at` 是本次开始采样的 UTC 时间。三个来源顺序采集，各自返回 `status=ok|unavailable`；某源异常只返回安全错误码，成功来源继续保留。这是当前观察，不是跨服务事务快照。

- `database`：`connections` 为 PostgreSQL 实例全部 client backend 连接数，含当前观察连接；`max_connections` 为总槽数，`reserved_connections` 包括普通保留与超级用户保留槽，`usable_connections` 是两者相减。`used_percent` 为连接数除以普通可用槽数，可超过 100%，不截断。查询使用短只读连接，退出或异常都释放连接及其数据库句柄。
- `disks.filesystems`：仅观察本机 `/`、`/share`、`/data` 中存在的路径，按文件系统设备号去重，返回 `key`、代表路径 `path`、`total_bytes`、`free_bytes` 与 `used_percent`。使用率按总容量减可用容量计算，包含预留空间，不扫描文件、不连接远程服务器。
- `execution_queue`：复用 ExecutionService 的健康读取；`queued_count` 来自 scheduler 的 queued 状态计数，包含配额、派发间隔与绑定等待；`active_count` 使用该服务的活动数量，`max_concurrency` 使用全部 capacity 分区限制之和 `total_capacity`。单个默认分区上限不能代表总并发，排队数也不能代表可立即派发数量。

预警阈值、持续时间、去重和恢复由 Portal System 的运行容量流程负责，见 decision_5ff0cb51ed84。

### `RestartPortal`

**重启一个 Portal 实例，或实例中的指定组件。**

- 参数：`deployment`（`dev` 或 `release`）、`components`（可选，取值为 `web`、`resource`、`execution-service`、`execution-worker`、`lineage`）。省略时两个部署都重启 `web`、`resource`、`execution-service`、`lineage`；`web` 指所选部署的 Web，其余组件是两个部署共用的后台服务。
- 结果：`request_id` 与 `components`。`request_id` 形如 `tfi-pair-restart-<uuid>`，也是执行这次重启的临时 systemd 单元名；`components` 是调用者给出的组件，省略时为空列表。
- 重启不向浏览器发倒计时；打开的页面在实时连接重连后发现新进程并重新加载。选中 `execution-worker` 时向 Worker Manager 发 USR1，即使构建标识相同也换代，正在执行的模型任务交接给新一代 Worker（decision_075f66430606）。
- 指令校验组件后用 `systemd-run --user` 启动该单元并立即返回；单元按组件顺序重启，最后检查所选部署 Web 的健康（decision_37f98f8fcb4b）。调用者通过 `GetPortalStatus` 读取当前健康状态，失败详情查看该单元日志；指令返回只说明重启已经发起。重启的组件包括 Portal Web 自身时，指令先返回结果，再开始重启。
- 独立 TFI 实例没有配对运行时，指令返回错误，服务由 `install_tfi_release` 管理。

### 发布 Release（系统脚本）

发布不是指令。系统脚本 `publish_release`（代码目录 `scripts/publish_release.py`）经站点配置绑定的固定 Portal 运维 Lineage 由 `RunScript` 运行，沿用真实调用身份，包装 `python3 code/scripts/tfi_dev.py publish`，权限为对该 Lineage 的 @admin（绑定与权限见 decision_5ff0cb51ed84 的“系统脚本”一节；发布流程见 decision_850e6248d680、decision_ab9880dc4c9d）。

- 脚本参数：`message`（本次发布的提交说明）、`paths`（要发布的文件或目录列表，路径相对仓库的 `code/` 目录，删除也会同步）或 `all`（为 `true` 时发布全部受 Git 管理的源码），二者必须且只能提供一个。
- 脚本输出报告：`status`（`published` 或 `failed`）、`commit`（发布提交 ID）、`paths`（Release 相对上次发布改变的文件，包含 Dev 上已有的其他提交）、`health`（`status: pending` 与激活 receipt 的路径 `receipt`）和 `push`（推送结果 `ok` 与远端名 `remote`）；失败时可有 `stage`、`error`、`release_advanced`。`paths` 过大时输出只给 `paths_count` 与产物 `publication.json`。发布器没有返回可读回执时 `status` 为 `failed`。
- 本站须配置 Dev 部署，脚本在同一实例中定位该 Dev 代码根并执行发布器。
- 脚本只提交发布动作；选择范围、撰写提交说明与验证功能由调用者完成。提交、Release 快进、推送和激活的顺序与失败语义统一见 decision_08bb2d9141f9。脚本在激活排队后结束，服务是否已加载新代码以 `health.receipt` 指向的 receipt 为准；脚本输出还提供 `status`，失败时可有 `stage` 与 `error`；`push` 单独反映推送结果，不能仅凭脚本结束或部分步骤完成推断全部发布成功。

## 设备

设备状态与 Terminal 指令由 Portal Web 执行。

### `GetDeviceStatus`

**读取 GPU 或磁盘的当前状态。**

- 参数：`kind`（必填，`gpu` 或 `disk`）、`device_id`（可选；省略时读取这一种类的全部设备；GPU 写 Device 的统一 ID，磁盘写磁盘资源 ID，例如 `nas_storage`）、`refresh`（可选，是否立即重新采集）。
- 结果：`devices` 列出读到的设备，另附这一种类的汇总。GPU 为每台服务器和 GPU 的显存、利用率和进程占用，未知的 `device_id` 得到空列表；磁盘为每个磁盘的容量、已用空间和健康状态。

### `CreateTerminal`

**为调用者打开一个 Terminal：Portal 主机上的 shell，或经 SSH 连到一台 Device。**

- 参数：`device_id`（可选；省略时打开 Portal 主机 shell）、`cwd`（主机 shell 的起始目录）、`cols`、`rows`（终端尺寸）。
- 结果：`session_id`、`alive` 与 `cwd`。会话之后由 Portal 页面通过 Terminal 的读写路由使用，会话只属于打开它的 User；Resident 不能打开 Terminal。
- Terminal 等于主机上的 shell。权限系统开启时按启用方案判定，默认方案要求“共享”上的 `@admin`；权限系统关闭时任何已登录的 User 均可打开。User 会话归属与 Resident 不可打开的限制继续由领域实现执行，不因权限系统关闭而取消。
- 页面上的所有启动方式都是这条指令：Society 工作台的终端面板（`/api/agent-workbench/local-terminal/start`）、新建 shell（`control` 的 `restart`）和 Device 详情页的“打开 Terminal”（`/api/terminal/start`）都先判定 CreateTerminal，没有权限时返回 403。`/api/me` 的 `access.allows.CreateTerminal` 为假时，Society 页面不提供终端组件，Device 页面不显示打开按钮。

## 执行账号与用量

执行账号与用量指令由 ExecutionService 执行。按账号打开或关闭 Resident 的接单，使用 `SetIntakeOpen` 的 `resident_ids` 批量形式（decision_2a3ff353165c）。

### `ListProviderAccounts`

**读取执行账号的额度窗口、余额或可用性与调度设置。**

- 参数：`account_id`（可选，只读取一个账号）、`refresh`（可选，是否重新采集外部额度；受刷新节流限制）。
- 结果：每个账号的额度窗口（剩余比例、重置时间、采样时间）、余额或可用性、调度设置，以及 `capabilities`（该账号支持的操作，例如能否修改调度设置、能否读取 Resident 接单明细；页面据此显示可用的操作）。每项数据带有新鲜度与采集错误；某个来源采集失败不影响其他来源。Resident 的接单统计由 SocietyService 维护，Home 的账号详情按调用者可读范围单独查询，见 decision_4dea0db1f45a。

- 结果另含 `default_codex_account_id`，表示全局默认 Codex route，供每日额度快照保持账号归属。

### `UpdateProviderAccount`

**修改一个执行账号的调度设置。**

- 参数：`account_id`、`max_concurrency`（可选，整数 2–256，省略时保留当前并发）、`dispatch_interval_min_seconds` 与 `dispatch_interval_max_seconds`（0–3600 秒，最大值不小于最小值）、`close_threshold_percent`（可选，有效额度严格低于正阈值时自动关闭该账号上 Resident 的接单）。余额型账号使用 `close_threshold_amount`（可选，余额低于这个原币金额时关闭接单）。另接受 `allow_credits`（可选 bool，默认 false，省略保留；仅 Codex 订阅账号可开启），派发间隔仍须同时提交最小值和最大值。既有并发 1 可继续使用，显式提交 1 会被拒绝。
- 结果：`settings` 为保存后的调度设置，包含 `allow_credits`、`credits_supported`、操作者与更新时间。ListProviderAccounts 的设置及 Home 摘要同步这两个字段。支持账号允许 credits、原生额度确已耗尽且有有效认证及正 credits/unlimited 观测时，可免于观察者的阈值关闭；used_up 如实记录，人工 Closed 与 Session scoped 授权各自保留。详见 decision_d40f59f5508f。
- 更新保存在对应账号的容量键。容量与间隔用于后续派发；阈值和偏好由后台观察者消费。两者均不打断在途执行。

### 账号登记、登录与 Backend 角色

执行账号的登记、页面内登录和 Backend 角色由 ExecutionService 执行，设计见 decision_7956d7cb4bde。调度设置仍由 `UpdateProviderAccount` 修改。

- `ListProviders`：参数 `refresh`（可选，检查可用版本并保存观察，不安装或激活运行时）。结果 `providers`：声明的 Provider、账号种类、能力摘要、运行时安装状态与可用版本。
- `RegisterProviderAccount`：参数 `account_id`、`provider`、`kind`（`subscription_login`、`api_profile` 或 `service`）、`route_id`（可选）、`config`（可选；`api_profile` 用 `config.api_id` 引用已有模型接口）、`max_concurrency`（可选，整数 2–256，省略时初始并发为 10）、`enabled`（可选）、`secret`（可选，`api_profile` 的一次性密钥，只写入密钥文件，不回显）。结果 `registration`。
- `UpdateProviderAccountRegistration`：参数 `account_id`、`changes`（配置、`enabled` 与初始并发 `max_concurrency`，显式提供并发时须为 2–256 的整数，省略保留）。结果 `registration`。调用信封的 `expected_version` 给出登记版本（`ListProviderAccounts` 每个账号的 `registration_version`）时按它比较，版本不符以 `instruction.version_conflict` 失败；省略时直接更新。
- `DeleteProviderAccount`：参数 `account_id`。账号仍有绑定会话或排队、运行中的执行时以 `instruction.conflict` 失败，`details` 给出 `reason: account.busy`、会话数 `session_count` 和执行数 `execution_count`；仍被 Backend 角色引用时以 `instruction.conflict`（`reason: account.role_in_use`）失败。结果为被删除的 `account_id`。
- `CreateProviderAccountLogin`、`UpdateProviderAccountLogin`、`GetProviderAccountLogin`、`CancelProviderAccountLogin`：参数都以 `account_id` 指定订阅账号；`UpdateProviderAccountLogin` 另有 `authorization_code`（登录流程回填的授权材料，授权码或完整回调地址，所需形式由 Provider 声明；只送到当前登录进程，不保存或回显）；`CreateProviderAccountLogin` 另有可选 `options`（对象，键与取值由 Provider 声明的登录选项决定，`GetProviderAccountLogin` 的 `login_options.schema` 给出允许的键和值，`login_options.values` 给出当前选项；例如 Kimi 声明 `region`：`mainland-cn` 为中国区、`global` 为国际区，切换区域会替换未完成的授权流程，省略时沿用原生选择）。Open、Update、Cancel 返回 `session`；Get 返回 `session`（尚未开始时为 null）与 `login_state`。每个账号同一时间只有一个登录会话。
- 账号相关的失败使用通用错误码，`details.reason` 给出具体原因，页面按 `reason` 选择提示：

| 情形 | 错误码 | `details.reason` |
| --- | --- | --- |
| 账号仍有会话或执行（`DeleteProviderAccount`） | `instruction.conflict` | `account.busy` |
| 账号仍被 Backend 角色引用（`DeleteProviderAccount`） | `instruction.conflict` | `account.role_in_use` |
| 上一次登录进程正在结束（Open、Delete），可稍后重试 | `instruction.conflict`，`retryable` | `account.login_busy` |
| 没有等待授权材料的登录会话（Update） | `instruction.conflict` | `account.login_not_awaiting` |
| 登录进程已不接收授权码，需要取消后重新开始（Update） | `instruction.conflict` | `account.login_unavailable` |
| 尚无认证观察且原生状态查询无法执行（Get、List），可稍后重试 | `instruction.owner_unavailable`，`retryable` | `account.login_unavailable` |
| 无法启动登录进程（Open） | `instruction.failed` | `account.login_unavailable` |
| 站点尚未设置 default Backend 角色，又没有给出其他可用角色 | `instruction.conflict` | `backend_role.default_missing` |
- `ListBackendRoles`：参数无，结果 `roles`。
- `UpdateBackendRole`：参数 `backend_role`（角色名，与 `CreateResident` 的 `backend_role` 同名）、`account_id`、`model`（可选）、`reasoning_effort`（可选）。结果 `role`。调用信封的 `expected_version` 给出角色版本时按它比较，新建角色时为 0；省略时直接写入。


接入流程先调用 `GetProviderAccountSetup(account_id)`，分别展示运行环境、授权状态、模型目录与声明的工具能力。运行时的安装与准备由系统脚本 `install_provider_runtime`（参数 `provider`，由真实调用者经固定 Portal 运维 Lineage 的 `RunScript` 运行并返回 `preparation`，见 decision_5ff0cb51ed84）完成：复用已安装程序，缺失时通过运行时 owner 准备，脚本在本次运行内等待结果，状态不是 `ready`、`pending` 或 `busy` 时以失败结束；状态也可从 `ListProviders` 或 `GetProviderAccountSetup` 观察。`CheckProviderAccount(account_id, model?)` 创建普通持久 Execution，返回 execution_id；`GetProviderAccountCheck(account_id, execution_id)` 只读取调用者可访问的执行，核对账号、登记与模型 API 版本、完成状态和预期回复。测试不调用工具，不能据此宣称工具已实测。UpdateBackendRole 可带 `verification_execution_id`；接入页面必须带此回执，只有匹配当前账号与模型的成功测试才能完成默认设置。已有高级角色编辑保持可用。

已配置且启用账号的最小探针及本人探针结果读取属于账号使用，默认要求共享 @viewer；结果 owner 继续核对真实调用者、账号、登记与模型 API 版本和执行终态。账号原生配置读取/修改、登记与登录仍要求共享 @admin。探针处理器仅在当前调用者具备 UpdateProviderAccountConfiguration 权限时执行既有服务启动或原生配置刷新；普通使用者不触发这些管理动作。运行环境未准备、账号禁用、目录或实际执行失败仍返回真实失败，不伪造就绪或测试通过。

### `GetUsage`

**读取按 Resident、Lineage 和时间归因的 token 用量。**

- 参数：`period`（`today`、`week`、`month` 或 `year`）、`group_by`（`resident`、`lineage` 或 `project`；`project` 把 Resident 经它当前所属的可读 Lineage 归入该 Lineage 所属的可读 Project，其余归入匿名项）、`provider`（可选）、`account_id`（可选）、`include_cached`（可选，是否计入命中缓存的输入）。
- 结果：周期总量、按时间的序列、按 Resident 或 Lineage 的排名、更新时间与来源状态。token 分为输入、其中命中缓存的输入、输出和其中的推理输出。
- 结果写在 `usage` 中：`totals`、`series`（`today` 按小时，`week` 与 `month` 按天，`year` 按月）、`ranking`（按总量从高到低）、`updated_at` 与 `source`（`status` 为 `ok` 或 `partial`，`partial` 时 `missing_windows` 列出未能读取的时间段；全部读取失败时指令以 `instruction.owner_unavailable` 失败）。每组 token 字段为 `input_tokens`、`cached_input_tokens`、`output_tokens`、`reasoning_output_tokens` 与 `total_tokens`（输入加输出）。`include_cached` 为 `false` 时，输入中减去命中缓存的部分。
- 周期和时间点按服务器的本地时区划分，与 Home 用量归因相同（decision_fc26f883773d）：`today` 从今天 0 点开始，`week` 从本周一开始，`month` 从本月 1 日开始，`year` 从今年 1 月 1 日开始。`series` 中 `today` 的时间点是带时区的本地整点，`week` 与 `month` 是本地日期，`year` 是本地年月。
- 排名只列出调用者有权读取的 Resident 或 Lineage，其余合并为一条匿名项（`id` 为空，`anonymous` 为 `true`），排在最后；规则与 Home 用量归因相同（decision_fc26f883773d）。总量和时间序列包含全部用量。不可读 Resident、未登记会话以及在 Lineage 分组下不可读的 Lineage，不泄露隐藏 ID，合并到该维度的匿名组。可读范围或归属读取无法确认时，指令以 `instruction.owner_unavailable` 失败。
- 返回 `collection_started_at`、`collection_finished_at` 和 `collection_windows`，记录实际采集时间及查询窗口；缓存读取和失败后保留的快照沿用原采集信息，不能以 HTTP 请求时间或 `updated_at` 代替。字段口径统一见 decision_fc26f883773d。
- `bucket_groups` 返回所选 `group_by` 的完整时段归属：`{bucket,groups:[{id,total_tokens,anonymous?}]}`。Today 为本地日小时桶，其他周期沿用日或月粒度；匿名、未观察与零用量的区别以及采集核对规则见 decision_fc26f883773d。
- 本指令汇总 Execution 账本，不包含 Home 的 Codex 账号日总量补差；不能把不同调用的采集区间当作同一瞬时快照。Home 补差、小时分组及账号额度同样本核对按各自领域契约处理，本篇不重复维护界面取证步骤。

### `GetProviderUsageEvents`

额度报告需要原始额度重置观察、每轮 token 计数和 fork 去重所需的会话关系。ExecutionService 从已登记的、Provider 声明了用量事件能力的账号读取这些记录，脚本经 ISA 分页接收；账号目录和凭证继续留在服务侧。

- 参数：`account_id`（已登记账号 ID 或其路由 ID，账号的 Provider 须声明用量事件能力，否则返回 `instruction.invalid_arguments`，详情含 `reason=provider.capability_unsupported`）、`since`、`until`（含时区的 ISO 时间，范围左闭右开，最多 60 天）、`cursor`（可选，上一页游标）、`limit`（默认 1000，范围 1–1000）。
- 结果：`account_id`、`records` 和 `next_cursor`。每条记录包含相对来源文件 `source` 与白名单投影 `record`：会话 ID、Provider 与 fork 来源，模型名，用户输入的发生时间，token 数和额度窗口。消息、指令、工具参数、模型回答和凭证不进入结果。
- 为还原模型上下文和 fork 去重，窗口起点之前的会话元数据与模型切换记录可一并返回；用量与用户输入时间严格限制在窗口内。分页按文件和字节位置继续，单页最多扫描 8 MiB；扫描上限先达到时允许记录为空且返回续页游标。调用方持续读取至游标为空。
- 查询只接受登记账号，不接受任意目录；跳过指向账号会话目录外的链接。游标绑定账号与时间范围，源文件分页期间被截断时返回参数错误，调用方重新开始查询。
- 本指令是只读指令，默认方案要求“共享”上的 `@viewer`，并要求有效的 User 或 Resident 身份（decision_b820faf42218）。脚本在私有临时目录重建脱敏输入，复用现有报告的去重与计算规则；输出 schema、文件名与目录保持兼容，审计来源标记为 ISA 投影。

## 模型接口

模型接口的登记与调用由 ExecutionService 执行。登记只保存密钥文件的路径引用。创建或修改时提交的一次性 `secret` 只写入密钥文件，不进入结果、日志和执行记录。

### `ListModelApis`

**列出已登记的模型接口。**

- 参数：无。
- 结果：每个接口的 ID、地址、启用状态、默认模型和超时设置。

### `CreateModelApi`

`kind`：主要协议：openai_compatible_chat（默认）、openai_responses、anthropic_messages 或 typesafe_system_one。

**登记一个新的模型接口。**

- 参数：`api_id`、`base_url`、`default_model`、`secret_file`（密钥文件路径）、`secret`（可选，一次性密钥：Portal 原子写入站点密钥目录下的 `<api_id>.key` 并把路径记为 `secret_file`，不回显）、`provider`（可选，Provider 标识）、`routes`（可选，每项明确给出 `backend` 和 `route_id`）、`models`（可选，模型目录；每项含唯一 `id`，可声明 `reasoning_efforts` 与 `enabled`）、`protocols`（可选，Agent Harness 可用的其他协议：`openai_responses` 为 `{}`，供 Codex；`anthropic_messages` 可含 `base_url` 与 `auth`（`bearer` 或 `x-api-key`），供 Claude Code；Chat Completions 无需声明）、`default_parameters`（可选，协议允许的默认生成参数）、`timeout_seconds`（可选）、`retries`（可选）、`headers`（可选，不含密钥）、`enabled`（可选，默认 `true`）。
- 结果：登记后的接口信息。

执行后端通过 `routes` 的明确绑定找到模型接口；没有绑定时报告配置缺失，不按登记顺序或启用顺序选择。接口登记与后端路线分别存储，路线通过 `api_id` 关联接口；同一后端路线只能绑定一个接口。

### `UpdateModelApi`

**修改一个模型接口的登记。**

- 参数：`api_id`、`changes`、`secret`（可选，一次性密钥，写法与 `CreateModelApi` 相同；轮换密钥就是再提交一次）。
- 结果：修改后的接口信息与新版本。

`changes.routes` 更新接口的明确路线绑定，`changes.default_parameters` 更新协议允许的默认生成参数；其他字段按登记接口的具名字段校验，拒绝未定义字段。

### `DeleteModelApi`

**删除一个模型接口的登记。**

- 参数：`api_id`。
- 结果：被删除的接口 ID。已经在进行的调用继续完成。

### `CompleteChat`

**调用一个已登记的模型接口，完成一次无状态的文本生成。**

- 参数：`api_id`、`model`（可选，默认使用登记的模型）、`messages`、生成选项（可选）、`response_schema`（可选）。生成选项写在 `options` 中，按上游接口的约定传入，例如 `thinking`、`max_tokens`、`temperature`。接口负责校验支持的选项与值；Portal 将 `options` 传给接口，并忽略其中的 `model`、`messages` 与 `stream`，使用指令参数选择模型和消息并读取完整回答。
- 结果：模型回答与用量；提供 `response_schema` 时另有 `structured`。
- `response_schema` 是回答必须满足的 JSON Schema。Portal 先校验它本身，格式无效时以参数错误拒绝，不调用模型；调用时在消息最前面加一条系统消息，要求只输出满足该 Schema 的 JSON。回答返回后，优先从代码块、其次从正文中取出第一个 JSON 对象或数组，按 Schema 校验后放入 `structured`。回答中没有 JSON 或不满足 Schema 时调用失败，并标记为可重试。
- 调用者必须明确选择接口，系统不根据调用者或任务自动选择。生成的文本不写入任何 Resident 的对话。

### `CheckModelApi`

**检测模型接口为 Agent Harness 提供哪些协议。**

- 参数：`api_id`（可选，已登记的接口）、`base_url`、`default_model`、`secret_file`、`secret`（可选，一次性密钥，只用于本次检测，不保存）、`headers`（可选，不含密钥）、`anthropic_base_url`（可选）。提供 `api_id` 时，其余参数覆盖它的登记值，用于在保存修改前检测；不提供时须给出 `base_url` 与 `default_model`。
- 结果：检测所用的模型，以及 `openai_chat`、`openai_responses`、`anthropic_messages` 各自的结果：`status`（`supported`、`unsupported`、`auth_failed`、`rejected`、`error` 或 `unreachable`）、`http_status` 与截断的 `message`；`anthropic_messages` 支持时另有可用的 `auth`。
- 每种协议向 Agent Harness 实际使用的地址发一次很短的非流式请求：`<base_url>/chat/completions`、`<base_url>/responses` 与 `<anthropic_base_url 或去掉 /v1 的 base_url>/v1/messages`。Anthropic 先以 Bearer 认证，被拒绝时再以 `x-api-key` 认证。返回 2xx 且内容符合该协议的格式才算支持；部分网关对未知路径返回网页，按不支持处理。
- 检测会调用模型，可能产生少量费用。它不修改登记；密钥不进入结果和日志，`message` 中出现的密钥替换为 `***`。

### `ListProviders` 的参数补充

`include_runtime`：默认 true；false 只读接入目录，不探测版本或准备状态，并忽略 refresh。

### `RegisterProviderAccount` 的参数补充

`reuse_existing`：默认 false；为 true 时仅复用显式指定的现有订阅登录目录，禁止空值落到默认新建目录。

### `UpdateBackendRole` 的参数补充

`account_selection`：auto（默认）：按后端种类顺序及可用额度选择；fixed：固定账号。

`backend_priority`：有序账号种类 ID，用于默认选择及自动切换；跨种类使用目标默认模型，API/服务种类须明确列入；省略保留原值，空数组限制在参考账号同类。

Telepus 绑定、提醒及服务控制改用工具，见 decision_692a484e9bea，不属于 ISA。

## 参数名契约

下表列出 arguments 内的顶层参数名；必填条件、类型和枚举以 GetInstructionSchema 为准。调用信封中的 expected_version、idempotency_key 与 wait_seconds 不列入 arguments。

| 指令名 | arguments 参数名 |
| --- | --- |
| `GetExecutionSettings` | 无 |
| `UpdateExecutionSettings` | `model_request_timing_enabled`、`harness_recording_enabled`、`harness_retention_days` |
| `GetPortalOperationBinding` | `operation` |
| `GetPortalStatus` | `deployment` |
| `GetRuntimeCapacity` | `include_disks` |
| `RestartPortal` | `deployment`、`components` |
| `GetDeviceStatus` | `kind`、`device_id`、`refresh` |
| `CreateTerminal` | `device_id`、`cwd`、`cols`、`rows` |
| `ListModelApis` | 无 |
| `CreateModelApi` | `api_id`、`base_url`、`kind`、`default_model`、`secret_file`、`secret`、`provider`、`routes`、`models`、`protocols`、`default_parameters`、`use_scope`、`timeout_seconds`、`retries`、`headers`、`enabled` |
| `UpdateModelApi` | `api_id`、`changes`、`secret` |
| `DeleteModelApi` | `api_id` |
| `CompleteChat` | `api_id`、`model`、`messages`、`options`、`response_schema` |
| `CheckModelApi` | `api_id`、`base_url`、`default_model`、`secret_file`、`secret`、`headers`、`anthropic_base_url` |
| `ListProviderAccounts` | `account_id`、`refresh` |
| `GetProviderUsageEvents` | `account_id`、`since`、`until`、`cursor`、`limit` |
| `UpdateProviderAccount` | `account_id`、`max_concurrency`、`dispatch_interval_min_seconds`、`dispatch_interval_max_seconds`、`close_threshold_percent`、`close_threshold_amount`、`allow_credits` |
| `ListProviders` | `refresh`、`include_runtime` |
| `GetProviderAccountSetup` | `account_id` |
| `GetProviderAccountConfiguration` | `account_id`、`include_provider_references` |
| `UpdateProviderAccountConfiguration` | `account_id`、`changes` |
| `CheckProviderAccount` | `account_id`、`model` |
| `GetProviderAccountCheck` | `account_id`、`execution_id` |
| `RegisterProviderAccount` | `account_id`、`provider`、`kind`、`route_id`、`config`、`max_concurrency`、`reuse_existing`、`enabled`、`secret`、`use_scope` |
| `UpdateProviderAccountRegistration` | `account_id`、`changes` |
| `DeleteProviderAccount` | `account_id` |
| `CreateProviderAccountLogin` | `account_id`、`options` |
| `UpdateProviderAccountLogin` | `account_id`、`authorization_code` |
| `GetProviderAccountLogin` | `account_id` |
| `CancelProviderAccountLogin` | `account_id` |
| `ListBackendRoles` | 无 |
| `UpdateBackendRole` | `backend_role`、`account_id`、`account_selection`、`backend_priority`、`model`、`reasoning_effort`、`verification_execution_id` |
| `GetUsage` | `period`、`group_by`、`provider`、`account_id`、`include_cached` |
| `BrowseProviderAccountDirectories` | `path`、`cursor`、`limit` |
| `DiscoverProviderAccountDirectories` | `provider` |
| `GetAccountResidentOverview` | `account_id`、`account_scope` |
| `GetActiveAgentOverview` | 无 |
| `GetAgentStatusSummary` | 无 |
| `GetAgentUsageSummary` | `refresh` |
| `GetKnowledgeTagsBinding` | 无 |
| `GetPortalAccessControl` | 无 |
| `GetPortalDataDirectories` | 无 |
| `GetPortalFeatureSwitch` | `name` |
| `GetPortalInstanceOperation` | 无 |
| `GetPortalNetworkSettings` | 无 |
| `GetPortalWallScheduling` | 无 |
| `GetScheduledTriggerOverview` | `fresh`、`refresh` |
| `ListPortalInstances` | 无 |
| `MeasurePortalDataDirectory` | `name` |
| `RefreshAgentStatusSummary` | 无 |
| `SetPortalFeatureSwitch` | `name`、`enabled` |
| `SetPortalWallScheduling` | `enabled` |
| `SubmitPortalDataAreaMove` | `area`、`target` |
| `SubmitPortalInstanceAction` | `name`、`action` |
| `UpdatePortalNetworkProxy` | `proxy`、`expected_revision` |


## 执行账号的原生默认配置

`GetProviderAccountConfiguration` 与 `UpdateProviderAccountConfiguration` 由 ExecutionService 管理订阅账号的原生配置，范围与字段由 Provider 适配器声明的原生配置 schema 决定。两者默认都要求对共享拥有 @admin；查询只返回声明允许的配置摘要与原生配置版本，不暴露完整配置、凭据或会话。不声明原生配置的 Provider 返回能力不支持错误。API Profile 的目标仍由模型 API 登记管理，不通过这组指令改变。

修改请求使用 `account_id`、`changes`（对象，字段与取值由声明的 schema 校验），并在调用信封提供查询返回的 `expected_version`。服务先核对账号种类、配置层、定义和版本，再通过适配器调用原生写入，由原生配置 owner 完成原子写入及并发版本检查。修改后回读已保存和实际生效的配置；结果不明确时保留 unknown，写入成功但回读失败时明确 committed，调用者先读取实际状态，不盲目重试。

默认值修改对后续新建会话生效，不重启账号进程、不重放输入，也不改写已存在会话的身份。旧会话仍受原生定义与管理策略约束；清理旧定义与修改默认值是不同操作，不能通过删除仍被引用的定义冒充历史会话迁移。

Codex 适配器是一个例子：它声明 `model_provider`（原生默认 Provider），`changes` 写作 `{"model_provider": "openai"}` 或该账号已定义的自定义 Provider ID，服务调用 Codex 原生 `config/value/write`；查询返回 Provider ID、自定义 Provider ID 列表与版本。

`include_provider_references` 是 Codex 适配器声明的检查项，声明支持时，配置查询只有显式提供 `include_provider_references=true` 才检查自定义 Provider 的原生持久会话引用。服务按 Provider 与全部来源类型过滤，每次只取一条，并分别覆盖普通及归档会话，仅返回存在性，不返回会话 ID、预览或正文。正向结果可证明定义仍被历史引用；未命中不能证明没有尚未持久化的在途会话，不作为无损删除的承诺。
