---
kb_id: decision_71aa039e3211
type: decision
project: AI员工
created_at: '2026-08-25'
version:
  number: 84
  created_at: "2026-08-25"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T09:26:02Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 10
metaness: 3
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_common/portal/database.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/hatg/store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/lineage/effect_script_journal.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/storage.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/input_scope.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/conversation_event_relay.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/runtime_read_models.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/state_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/lineage/state_domains.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/conversation_stream.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/postgres/database.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/lineage/catalog.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/catalog.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_lineage_object_state.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_lineage_catalogs.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_resident_resource_projection_outbox.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_conversation_projection_authority.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/notifications/stream_sources.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/lineage/program_polling.py
  related:
  - decision_0e043d5f81be
  - decision_1b2bdf5c33d6
  - decision_86aed2f0e8c7
  - decision_b1ab45c4b3ec
  - decision_abaedeefca6f
  - decision_898b8911a2ff
  - decision_6fc653d55c79
  - decision_d918ebebc062
  - decision_c524c775e0be
  - decision_4adcc1ff2f2c
  - decision_8b2fa224616b
  supersedes: []
  derived_from: []
---
# LineageData：当前事实、领域工作与长期运行记录

LineageData 是 SocietyService（decision_1b2bdf5c33d6）的数据层：它把 Lineage 与 Resident 的当前状态保存在 Portal 统一的 PostgreSQL 数据库中。Lineage 是一组 Resident 及其协作定义，Resident 是可以跨多次模型会话持续存在的 Agent 身份。Society 页面上看到的团队结构、节点位置、组件的运行状态、Resident 的对话进度，重启之后仍然一致，靠的就是 LineageData。

本篇说明 LineageData 保存哪些数据、稳定身份和运行状态比较写入怎样挡住过时的写入、事务怎样保护跨表的一致性，以及对话事件与资源投影怎样可靠地送出去。Lineage 聚合在业务上包含什么见 decision_6fc653d55c79；页面怎样呈现见 decision_4adcc1ff2f2c；各服务的数据怎样划分见 decision_86aed2f0e8c7。

## 必要概念

- **当前事实**：系统现在采用的值。LineageData 保存当前的定义和运行状态，不保存每次修改的完整内容；订阅直接使用当前 revision，不保存编辑摘要历史；Trigger Path 保存触发起因、目标步骤、前驱、连线与分发结果；Resident 的执行事实统一保存在 AgentData。
- **revision（Lineage 版本）**：Lineage 定义每次成功修改后推进的计数，用于页面失效、WatchLineage 游标及定义提交的可选版本前提。比较、并发合并与回滚合同统一见 decision_d918ebebc062。
- **layout_revision 与 runtime_revision**：节点坐标和运行状态各自的版本号。拖动节点只推进 `layout_revision`，运行推进只推进 `runtime_revision`，都不改变 revision。
- **图对象身份**：节点、连线和组件使用永久稳定 ID。已删除的 ID 不得复用；重新创建的对象取得新 ID。
- **删除事实**：主身份及有效引用从当前图移除。统一删除记录保存原 ID、原归属、操作者和起因。跨 Lineage 移除引用只解除引用关系。
- **比较后写入（CAS）**：提交时核对当前运行状态与调用方读取的状态，并检查目标仍属于当前 Lineage 且未删除。
- **游标（cursor）**：Resident 对话事件的位置，每个 Resident 单调递增。读取方可以请求某个游标之后的事件。
- **发布任务（outbox）**：与业务修改在同一个数据库事务中写入的“待同步”记录。后台投递器随后取出，把结果同步给另一个服务。
- **租约（lease）**：带截止时间的独占领取。领取时生成的 `lease_token` 证明完成或失败的回报来自当前领取者。

## 组件与所有权

| 组件 | 负责什么 | 拥有的数据 |
| --- | --- | --- |
| SocietyService 领域模块 | 校验 Lineage、Resident 和运行写入，组合查询结果 | Lineage 与 Resident 的业务规则 |
| `LineageDataStore`（`society_service/state_store.py`） | 把结构化的值映射到 PostgreSQL 表，提供事务、结构初始化与校验、健康信息 | LineageData 的表结构与当前记录 |
| Lineage 定义的写入者 | 创建、修改、删除 Lineage | revision、当前定义与对象删除状态 |
| 各运行领域的写入者 | 推进所属领域的待处理工作，并提交 Trigger Path 的进度和结果 | 各领域工作表与 Trigger Path 表 |
| Resident 对话流（`management_portal/society_service/resident/conversation_stream.py`） | 提交对话状态、输入状态和对话事件 | 每个 Resident 的对话游标与事件；消息正文和模型对话记录归 AgentData（decision_b1ab45c4b3ec） |
| 对话事件转发器（`management_portal/society_service/resident/conversation_event_relay.py`） | 把新提交的对话事件发布为变化通知 | 本进程已发布到哪里；不保存业务事实 |
| 资源投影发布者（society_service/resident/resource_projection.py） | 持有统一任务租约后重读当前身份，同步给 ResourceService | Society 拥有发布任务，ResourceService 拥有登记 |
| 指令内核（`hatg/store.py`） | 保存 SocietyService 写操作的恢复记录和过期请求的防重摘要 | `instruction_executions` 的 SocietyService 分区 |
| Effect 恢复维护者 | 终态提交后释放原 ISA owner 的恢复依赖 | 统一任务 society.effect_cleanup，按原 caller、指令 ID 和恢复键核验 |

## 设计点

- **LineageData 只由 SocietyService 读写。** 其他服务通过 SocietyService 的指令或 Domain RPC 访问这些数据，不直接连接这些表。
- **定义、布局和运行状态各自有版本号。** 调用方只刷新真正变化的那一层；拖动节点不会被当成 Lineage 定义的变化。
- **已删除的 ID 永不复用。** 旧页面或工作进程无法向已删除对象写入。Function Block 再展开保留仍存在的内部 ID；曾删除后重新出现的内部对象分配新 ID，client_key 只负责模板对应关系。
- **坐标只保存给当前存在的对象。** 批量保存坐标时，不存在或已删除的对象被跳过并在 `missing_object_ids` 中返回，其余坐标在同一事务中保存；数据库出错时整批回滚。
- **关系工作写入检查当前身份和并发状态。** 定义与交接、吸收工作写入使用 `lineages` 行上的 `FOR NO KEY UPDATE` 锁，串行提交对同一身份的修改；该锁允许独立 Program 和 Mailbox 进度插入时的外键检查，不阻塞它们。目标已删除、移出或被修改关系的当前值已变，比较写入整批失败。
- **运行状态只保存当前值。** 同一命名空间、同一对象的成功写入覆盖当前状态并推进代次；需要历史或审计的领域使用自己的日志。
- **对话事件与游标在同一个事务中提交。** 事件写入 `conversation_events` 的同时推进 `conversation_states.cursor`，读取某个游标之后的事件总能得到稳定、有序的结果。
- **Resident 的修改与待同步记录一起提交或一起回滚。** 事务成功后，即使 ResourceService 暂时不可用，待同步记录也保留下来，稍后重试。
- **发布确认核对当前代次。** 领取者按任务租约完成，确认事务比较当前任务 ID、修订和 Resident 身份，并发的新修订仍须发布。

## 数据位置与结构版本

LineageData 通过 `PORTAL_DATABASE_URL` 连接 Portal 统一的 PostgreSQL 服务，使用其中的 `society` schema；这个 schema 只包含 LineageData 的表。测试环境设置 `PORTAL_DATABASE_NAMESPACE` 后，schema 名加上这个前缀，例如 `<namespace>_lineage`。连接池大小由 `PORTAL_POSTGRES_DOMAIN_POOL_SIZE` 决定，默认 8。Dev 与 Release 两个实例共用同一份 LineageData。

结构标识由代码提供，各负责者初始化和检查自己的存储。当前对象只保存业务事实。

Society 保存核心领域表。可选功能使用各自 schema，按自身的状态声明维护表。应用配置由 application_targets 按应用名保存目标，跨 Lineage 的人类通知归 lineage_human_notifications。

Family 个人设置中，family_chat_preferences 分开保存 muted_member_ids（通知）、excluded_member_ids（自动路由）和 solo_member_id（对话）；family_chat_inputs 仅冻结原输入的 excluded_member_ids/solo_member_id。显式 v65→v66 转换保留旧 M 的路由约束并迁为 Exclude，新通知 Mute 默认关闭；不删除消息或更改既有输入目标。预演完整执行并回滚，正式转换校验身份与路由快照一致；代码与 Dev/Release 共用结构协调切换，不在服务初始化内兼容旧结构。

## 各类表保存什么

### Lineage 定义与布局

| 表 | 内容 |
| --- | --- |
| lineages | 名称、说明、Project、Leader、修订、布局修订及项目入口标志。每个 Project 仅一个入口。 |
| lineage_nodes | 节点稳定身份、唯一归属及控制配置。Resident 身份由 residents 保存。 |
| `lineage_node_references` | Project 画布等对其他 Lineage 节点的引用，不改变节点归属 |
| lineage_components | 组件配置。Resident 名称与 backend 读取当前身份。 |
| lineage_edges | 连线身份、端口、note、调用配置及观察目标边 target_edge_id。 |
| `lineage_handoff_items` | Workspace 交接项：来源、目标、传输方式及方式所属参数 |
| `lineage_handoff_invocations` | 交接后的调用配置：启用、提示词、上下文引用、技能和工作目录 |
| `function_blocks` / `function_block_elements` | Lineage 自有的 Function Block：名称、来源模板和位置，以及块直接包含的 Resident、组件、连线和子块（decision_5b5653c3eaa5） |
| `families` / `family_residents` | 哪些 Function Block 是 Family（沿用 Function Block ID）、Family 参数，以及门面、steward、Router 和成员角色（decision_44cf587c1721） |
| `lineage_layout_positions` | lineage_id、object_id、x、y；整张布局的版本由 Lineage.layout_revision 管理 |

图的数组排列不表示 Leader、执行顺序或权限。Program 由上述表批量组装为接口对象。运行代码不保存或读取 program_json、node_json、edge_json，也不提供旧表兼容读取。Family 保持 Function Block 实现，由 families 与 family_residents 保存专属事实；成员没有 ordinal。

各应用接收目标保存在 `application_targets`，每个应用一行，以应用名为键，目标填在 `resident_id` 或 `lineage_id` 中的一个。应用按自己声明的目标类型读取配置；摘要写入仍只接受配置的执行 Resident，并验证认领关系。

### 当前工作与长期记录

数据库保存重启后仍需履行的工作、人工控制、会话连续性和已发生的事实。工作表由对应领域独占写入，完成并写好长期记录后清理；接口可以批量组装多个领域的结果。

| 表 | 唯一职责 |
| --- | --- |
| lineage_program_work | 按 Lineage、集合及对象键保存事件源游标、算子状态、投递档案、待送事件及到期通知。 |
| workspace_handoff_work | 以 kind 区分 Workspace 交接和上下文吸收进度。 |
| `effect_work` | Effect 的未完成执行检查点 |
| lineage_move_operations / resident_creation_operations | 当前跨 Lineage 移动与 Resident 创建工作。 |
| `family_relays` / `family_quota_reviews` / `family_quota_migrations` | Family 转交、额度审查与迁移各自的当前工作 |
| `resident_mailbox_progress` | Mailbox 消费与输入组装进度；消息仍只在 Mailbox |
| `lineage_shared_state` | 显式共享状态单元 |
| lineage_human_notifications | 待处理的人类通知。无所属 Lineage 时归属为空。 |
| `lineage_resource_projection` | 资源描述发布水位 |

不存在通用 namespace/record_key 存储入口，也不持久化整份 Program 快照。运行器按领域提交变化的对象行。

Program 工作状态按对象加锁和读取。每个事件源、连线、算子和投递档案各有一把事务级咨询锁，过期投递列表整体一把。一次事务只读取并锁定它实际用到的对象，提交时只写变化的行；同一 Lineage 中处理不同对象的工作互不等待，例如一个定时事件源在推进时，另一个事件源的投递照常提交。需要一组对象时一次性加锁，类别按“事件源 → 连线 → 过期投递 → 算子 → 投递档案”的顺序，同一类别内按对象 ID 排序，避免互相等待成环；违反这个顺序的加锁会记录带调用栈的警告。过期投递的清理按连线进行，处理积压时才扫过全部连线。只读的投递档案和算子状态查询直接读取单个对象，不加锁。Resident 最近执行从 execution_runtime.executions 读取，Effect 最近结果从 trigger_path_steps 读取，不保存第二份结果缓存。查询按 Lineage、Resident 或组件身份及发生时间索引定位，不能扫描全部历史。Lineage 的 runtime_revision 只用于当前运行状态的失效通知与并发控制，不表达历史图版本。

Program 工作对象在写入时规范化。事务仅处理触及的对象，校验 ID，去重并截断游标列表，将计数限制为非负整数，并按限额整理待投递内容。整组与单对象查询直接读取已存字段。连线恢复继续使用持久的 `owner_recovery_checked` 标记。

SocietyService 启动时恢复待办、执行协调与日常维护，并在配置启用时同步模板。启动与读取均不依据规范化规则编号扫描、重建或回写 Program 工作对象。发现实际结构不符合领域契约时，先记录受影响对象和具体字段；确需维护时单独处理。图修订、写入锁和并发条件继续由原 owner 校验。2026-10-19 上线时的核验覆盖当时 33 个有运行数据的非个人 Lineage。

### Resident

| 表 | 内容 |
| --- | --- |
| `residents` | 当前身份、名称、登记阶段、人工输入开关、配置及 Fork 来源。配置字段由配置负责者写入，来源仅用于追溯。删除人的身份、时间及原归属进入统一删除记录。 |
| `resident_workspace_bindings` | Resident 与 Workspace 的多对多绑定及用途说明；权限由权限系统负责，自有 Workspace 由 Workspace 身份表表达 |
| `families` / `family_residents` | Family 以 Function Block 实现，独立存储实例配置及成员关系 |
| `resident_sessions` | 会话连续性、上下文重置与压缩、重启、工具刷新、当前恢复进度以及用量与错误等观察值。观察值不决定调度。 |
| resident_execution_work | 当前执行协调、准备进度、游标和停止意图。按执行 ID 读取 Execution 拥有的原请求。 |
| business_tasks.tasks | Society 的 Resident 投递、资源发布、执行释放和生命周期工作，按任务种类、原身份与代次区分。 |
| `resident_mailbox` | 等待执行、合并和重新排队的输入；接纳后的输入归属由 agent.execution_inputs 记录 |
| `trigger_paths` | 一次 Event 或独立 Effect 启动的身份、起因、时间、最终分发结果与汇总状态，删除 Lineage 后保留 |
| `trigger_path_steps` | 本次触发中的 Effect、Operator、Resident 目标步骤及未送达的连线；每步记录前驱、经过的连线、时间与结果 |
| `trigger_path_work` | 尚在推进的步骤、排队投递、事件分发进度和待发通知；路径结算并送完通知后移除此行 |
| `input_scopes` | 业务调用为某条 Resident 输入登记的发起者和授权描述，用于允许该发起者读取或取消这条输入；登记后不可修改 |

Resident 的当前归属以 `lineage_nodes.lineage_id` 为唯一事实，通过 node_id=resident_id 关联；当前 Project 与 Workspace 投影从各自负责者读取。来源、配置、绑定与运行观察分别持久化，Fork 初始化上下文由 Agent trace 保存，API 返回的聚合 record 不能整份作为 JSON 回写。普通状态保存保留数据库中最新配置，配置 owner 才显式提交配置修改（decision_8b2fa224616b）。删除字段只能由删除领域更新，未知历史字段保留为空，不凭缺失内容虚构身份或权限；旧独立删除表已移除，不提供恢复入口（decision_0f57656a2acd）。

批量状态与消息可见性读取使用当前身份、执行配置和 Family 角色，不组装 Workspace 路径、绑定投影或 Watchboard。Watchboard 安装由 Lineage 组件表达，清单、配置和状态属于自有工作区文件，页面由 Watchboard 读取入口投影，不进入持久 Resident 记录。完整 Resident 视图仍由相应读取入口组装；同一批成员共享的 Lineage 目录只解析一次。批量状态响应中的发送权限按当前用户在本次请求内判断一次，各 Resident 的删除状态仍单独检查；权限判断不跨请求缓存。

### Resident 对话

| 表 | 内容 |
| --- | --- |
| conversation_states | 已发布的界面游标、状态及当前活动。运行配置和排队输入分别按身份配置和 Mailbox 读取。 |
| `conversation_input_states` | 每条输入的状态（`queued`、`running`、`completed`、`failed`、`cancelled`）、错误和更新时间；`conversation_input_states_state_idx` 按状态读取。回复不在这里保存：读取时从 trace 的消息投影推出最终回复（AgentData `chat_message_positions` 按 `reply_to` 查找，decision_b1ab45c4b3ec、decision_c524c775e0be；LineageData v29 删除了 `reply_message_ids_json`，ET 10-07） |
| `conversation_events` | 以“Resident + 游标”唯一的对话事件：事件类型、所指对象 ID、发生时间和内容；`conversation_events_type_idx` 按 Resident、类型、对象和游标查询。消息事件只保存消息头（ID、`role`、`reply_to_message_id`），正文在读取时由聊天服务从当前 trace 或运行通知填入（ET 10-07；10-07 一次性去掉了旧事件中的正文） |

### 指令记录

| 表 | 内容 |
| --- | --- |
| `instruction_executions` | SocietyService 执行的写操作恢复记录，新增 `recovery_key` 保存可信 Lineage 运行依赖；各 ISA owner 的同名表遵循同一契约 |
| `instruction_executions` 中的 `expired` 行 | 按服务保存请求摘要与原回收时刻，在剩余保护期内拦截重试，按指令 ID 查状态时隐藏 |

### ISA 恢复窗口与保护归属

四个 ISA 服务各自在 `instruction_receipts.instruction_executions` 的所属分区保存写操作回执。LineageData 访问 SocietyService 分区。只读调用跳过回执写入。活动锁、中断判定、投影恢复、保留期及旧键重试遵循 decision_898b8911a2ff。

到期回收带键记录时，删除执行记录与写入防重栅栏在同一事务提交。栅栏只保存请求身份摘要和回收时间，不复制调用正文、响应或可读身份，不能作为永久审计。`recovery_key` 由可信运行上下文提供；Effect 的长期事实提交与依赖释放之间由统一任务衔接，不直接更新其他 owner 的执行表。

### Effect 终态与恢复依赖释放

Society 提交 Effect 终态与长期 Trigger Path 时，在同一事务受理 society.effect_cleanup。载荷保留原 caller、激活身份及指令 ID，不复制调用参数或结果。

提交后，持有任务租约的处理者请原 ISA owner 核验并释放对应恢复依赖。清理失败重试，已删除 Lineage 的任务仍须履行。原指令尚未确认时继续保护。
## Lineage 定义、布局和删除

图写入 owner 在定义事务内比较现有关系的完整值，只为新增或变化的关系发出批量写入；无变化的成员关系不逐条提交 UPSERT。连线、观察目标和交接项共用稳定身份与同一次定义提交，普通连线只清除实际存在的旧交接或观察关系。批处理保留唯一性、对象归属、删除记录及 revision 检查，不改变定义事务的原子性。


```mermaid
sequenceDiagram
    participant C as SocietyService 修改
    participant D as 定义事务
    participant G as 图对象身份
    participant L as 坐标
    C->>D: 提交规范化后的定义
    D->>G: 新对象建立稳定身份，拒绝复用已删除 ID
    D->>G: 移除主行，登记删除身份并受理清理任务
    D->>L: 保留仍存在对象的坐标，清理失效坐标
    D->>D: 推进当前 revision
    D-->>C: 新的 revision
```

未改变的行不做无意义写入。删除 Lineage 在同一事务中登记稳定身份与代次，冻结跨服务清理信息并移除当前定义。永久 Trigger Path 保留。重试以原删除和任务身份为准。

`upsert_layout_positions` 读取当前的 revision 与 `layout_revision`，只为仍存在的对象写坐标。至少一个坐标确实变化时，Lineage 的 `layout_revision` 加一。返回当前 revision、新的 `layout_revision`、更新时间和排好序的 `missing_object_ids`。

## 运行状态的比较写入

交接和吸收工作按关系 ID 比较写入。事务锁定 Lineage，核对目标仍有效及被修改关系的当前值；同一关系冲突时抛出 `RuntimeCASConflict`，不同关系的并发修改可以合并。只更新变化的行并推进 `runtime_revision`。节点观察是Trigger Path 与 Execution 的读取投影，不接受第二份状态写入。

Resident 的人工输入开关只由输入控制领域提交；普通记录保存必须保留数据库中最新的开关。工作状态由该开关、当前轮次、Mailbox 和 Execution Scheduler 组成，空闲无需建立工作行。停止先持久化当前轮次的意图，不依赖远端服务是否可达。

终态投影及 Execution 确认完成后回收 resident_execution_work。未完成的释放由统一任务 society.resident_execution_release 负责。执行及输入归属按原 ID 保存。CAS 比较工作修订，事件游标在同一执行内单调推进。

`conversation_states` 是与事件游标配套的已发布界面快照。控制查询读取实际负责者，不能拿界面快照判定是否可启动或取消工作。Execution 批量控制读取最多 500 个执行，按提交者校验，不返回请求、结果正文或完整事件。

## 对话事件与通知

Execution 结束后，对话投影提交其输入的终态；重新排队与终态投影共用对话事务边界。输入状态统一关联 agent.execution_inputs 和 execution_runtime.executions，准备阶段失败也有执行记录。当前 Mailbox 或执行协调工作优先于旧的终态；迟到的 running 投影不能覆盖已完成执行。显式重新执行分配新 execution_id，传输重试沿用原 execution_id。单条输入、筛选、快照和通知使用同一规则，分页前完成状态合并；查询按输入与执行索引读取，不解析完整历史正文。

Resident 对话流在一个事务中提交状态、输入状态和新事件；事件游标取这个 Resident 当前游标加一。业务事务在提交时记录对话变化，永久对话事件保留自己的连续游标。

转发器订阅本进程的公共监听，按变化游标读取。首次连接和游标过期时，从一致快照取得当前状态及变化头部。成员 Resident 的事件属于 Family 门面转来的消息（回复、输入状态、运行状态或活动）时，转发器同时向门面 Resident 发布 `portal.resident.changed.<门面 ID>.projection`（`kind: "facade_projection"`，带成员 ID 和游标），查看门面对话的页面据此重新读取（decision_44cf587c1721）。转发器出错时记录最近错误，至少等待 0.5 秒后重试。通知只让页面更快发现变化，页面仍以对话快照和游标补读为准（decision_abaedeefca6f）。

当前活动作为界面观察值更新，读取者经公共变化通知重读活动快照。活动不写永久 conversation_events，也不推进对话游标。WatchConversationEvents 和游标补读只返回已记录事件。

LineageData 保存事件的外层结构（类型、所指对象、时间和内容）与对话状态。完整的消息正文和模型对话记录归 AgentData 保存：事件记录发生了什么和先后顺序，模型内容正文以当前 trace 为准，纯 UI 通知归运行记录。转发器和游标补读在送出事件前，按消息 ID 一次批量通过聊天服务取当前的内容消息或运行通知填进事件，结束的输入同时填上最终回复；trace 中已经没有的消息，事件不带内容、标 `payload_omitted`，读取方改读快照（ET 10-07）。

## Resident 投影任务的领取、确认与重试

Resident 修改事务同时受理发布任务。Society 领取 society.resident_projection 后按当前身份读取一致快照，向 ResourceService 同步。只有持有本次租约并匹配当前任务 ID 和修订才能完成、推进登记状态为 ready。失败由统一任务存储按租约重试。

资源发布时，Resident 的组织层级 `principal_hierarchy.level` 根据当前所属 Lineage 与 Leader 关系重新计算。成员迁移或 Leader 变更可能发生在投影内容入队之后，旧内容携带的层级不作为发布依据；类别、作用域、名称、归属和生命周期仍与当前事实严格核对。

## 生命周期操作的持久恢复

- **Resident 身份提交之后，未完成的清理仍然可以继续。** 删除、清空上下文或释放会话需要跨文件、Provider 或服务执行时，先在业务事务中记录操作 ID 和待执行步骤，再由恢复者在状态锁之外执行。这条记录独立于 Resident 的身份行，删除身份不会连带丢掉尚未完成的清理。
生命周期工作按业务身份和任务 ID 受理，保留恢复所需的步骤、原会话和目标身份。领取者在原对象约束下推进，并核对并发替换。

外部动作逐步幂等执行。GetMoveOperation 按业务操作标识读取迁移事实，释放旧会话须核对冻结身份。

## PostgreSQL 事务与并发

读取缓存仅在存取缓存条目时持有全局短锁。消息计数等需要访问存储的计算按读取种类、Lineage 和查看者分别合并；同一范围的并发读取复用结果，其他 Lineage 及定义缓存的读取不等待该计算。缓存有效性由当前 revision、正式定义内容、Resident 游标和查看者范围的依赖指纹决定。Resident 与 Family 的名称等身份事实可独立于图编排版本改变；缓存须核对本次已读取的正式内容，不能仅凭图版本相同或写进程中的本地失效继续返回旧身份。此核对不另读一份数据库快照，不推进图编排版本；读进程池复用依赖未变的有效条目，不在每次 RPC 前清空。

资源描述发布在同一物理事务中锁定本次涉及的 Resident 身份行、当前成员归属行、Lineage 身份行及已有 Workspace 绑定行，再核对当前事实并提交描述与来源收据。Resident 的父 Lineage 同时受保护，因为它决定 Project 与组织层级。成员集合的写入通过所属 Lineage 身份行串行提交；Workspace 删除直接解除的既有绑定也与投影互斥。不存在或已删除的身份在发布前拒绝，不能靠描述重建身份。锁以稳定 ID 排序，重叠领域写入造成冲突时立即结束本次尝试并保留原发布工作重试，避免跨领域锁顺序形成死锁。此过程不取得全表共享锁；无关 Lineage 的图修改、同一团队其他 Resident 的独立身份修改及运行进度可以继续。目标身份和生命周期写入仍与描述提交互斥，防止已删除或已变更的对象被旧描述覆盖。

LineageData 通过显式事务、行锁和条件更新保护领域提交，外键、唯一约束和检查约束由数据库强制执行。公共连接池、嵌套事务和事务重试规则统一见 decision_86aed2f0e8c7；本域业务临界区与定义并发规则见 decision_d918ebebc062。

## 删除、恢复与健康

删除移除当前身份、关系、配置与绑定，按统一协议保存删除事实和清理任务。删除后停止接单和调度。对话、Agent trace、Execution 和长期 Trigger Path 继续按原稳定 ID 和权限读取。

删除 Lineage 后保留永久 Trigger Path 与已受理的清理任务。待确认的 Effect 调用仍须到原 owner 核对结果。

重启后按领域当前事实及统一任务恢复未完成的工作。通知用于唤醒。

健康读取报告代码定义的结构标识与数据库显示名，避免逐表计数。

消息正文以 AgentData 当前 Segment 版本为准。Portal 包装只增加外层，不改写用户正文；Mailbox 保存包装后的待投递内容，交付后不保留第二份未包装正文。Harness 创建新版本、替换当前 trace 引用并另存转换关系。LineageData 的输入状态和事件头记录业务经过，不决定某条内容是否显示或是否发给模型。纯 UI 卡片、统计及清空动作由 AgentData 运行记录保存，不占据内容 trace。


自有 Workspace 的删除同时注销其中登记的子目录 Workspace，并在同一事务中解除对应绑定。Family Steward 的 `family_memory/` 属于此范围；外部共享路径不受影响，活跃 Resident 自有 Workspace 不允许被误删。受影响的存活 Resident 通过持久清理任务重新生成 Workspace 文档及资源投影，文件删除在注销完成之后执行。


## 当前定义与通知

Lineage 配置只保存当前值；不建立编辑历史表。WatchLineage 以当前 revision 合并发送 `{lineage_id, cursor}` 失效通知，客户端重新 GetLineage，不承诺逐次提交回放。Trigger Path 保存起因和步骤。Resident 步骤的状态随输入回执在同一事务中更新；观察执行时按 Resident 与输入消息身份从 AgentData 读取。

v47 / AgentData v15 → v48 / AgentData v16 使用一次性迁移。先将一致性备份恢复到独立 PostgreSQL 并验证转换，再隔离所有旧结构写入者，在单事务中转换并校验。保留原执行、消息、Segment、Payload、Sequence 与输入身份；旧 Run 事实按 Event 或独立 Effect 起点重建 Trigger Path，旧轮次收据归入 Execution 与输入关联。无法证明关联时迁移报错，不猜造因果关系。移除 lineage_run_records、resident_mailbox_rounds、resident_active_turns、pending_resident_invocations 与旧轮次序列，旧结构不进入运行时兼容分支。


Lineage 列表在每次请求内统一核验当前 actor 的有效身份，并将该结果用于列表可见性与管理能力。此项判断只依赖 actor，不随各 Lineage 重复查询，也不跨请求缓存。资源权限批量投影与图摘要批量读取仍按各自职责执行；权限系统对每条指令的检查保持有效（decision_b820faf42218）。

格式标签的读取按实际兼容性处理，规则见 decision_86aed2f0e8c7。描述性标签不作为服务启动条件；确实承担身份、协议类型、内容摘要或并发控制的字段继续由对应 owner 核验。


## 可选汇报配置与健康读取

Resident 批量读取以配置行的 JSON 投影取得可选 reporting_json。列不存在时返回空值，汇报策略解释为 off/medium、configured=false；无 reporting 的普通设置写入不引用该列。显式保存 reporting 仍需要真实列，缺列时操作明确失败，不伪称成功。非法非空策略不会被默认值隐藏。通过正式升级补列后再保存即可，居民列表、会话和无关设置不等待这项升级。

health 以实际数据库可访问性为基础，描述性 meta 表或标签缺失时报告未知标签；已有 metadata 的实际读取损坏、连接错误仍明确返回。完整结构诊断函数仅供显式诊断/迁移使用，不再进入初始化检查。


完整 Resident 批量投影在单次读取内复用相同路径的规范化结果，包括共同 Lineage 目录、额外 Workspace 和自有 cwd。返回记录仍各自隔离，绑定字段校验、重复身份检查和删除投影保持有效。路径观察不跨批次保留；后续登记、移动、删除和绑定写入继续在各自的事务保护内重新核对路径。

职责画布首次通过 `GetLineage(lineage_id, function_block_id)` 读取指定 Function Block。同一份经授权的定义快照提供 revision、职责成员、嵌套元素和连线端点；节点引用沿用 Project 的可见性规则。此读取跳过运行态装配。展开完整画布时省略选择参数；职责保存沿用读取时的 revision 做并发校验。