---
kb_id: decision_86aed2f0e8c7
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 67
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T04:54:45Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 10
metaness: 3
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_domain_storage_migration.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/management_common/test_portal_database_factory.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/permission_system/access/identity_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/domain_database.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/portal/database.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/postgres/database.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/state_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/agent_data/data_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/scheduler/service.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/config.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/registration.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/workbench/integration/resource_index_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_agent_data_store.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_execution_service_contracts.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/service.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/state/notifications.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/state.py
  related:
  - decision_0e043d5f81be
  - decision_f55bac7fc199
  - decision_99bb5dc0f96b
  - decision_abaedeefca6f
  - decision_f67ae5e70793
  - decision_71aa039e3211
  - decision_b1ab45c4b3ec
  - decision_6ad0384e020d
  - decision_b6e74d78f7b6
  - decision_8dc6b3d03ca7
  - decision_850e6248d680
  supersedes: []
  derived_from: []
---

# Portal 领域数据所有权与数据库分区

Portal 自己产生和修改的业务数据与运行数据，都以 PostgreSQL 为唯一的权威来源。所有 Portal 进程通过环境变量 `PORTAL_DATABASE_URL` 连接同一个 PostgreSQL 服务，每个领域使用自己的 schema（数据库中的命名分区，包含一组表、索引和约束）。共享文件只保存外部系统自己拥有的数据、正文与附件、部署时的引导配置、独立的密钥文件、可以重建的投影和非权威的诊断信息。

本篇给出 Portal 的数据所有权地图：哪项数据由哪个组件负责、存在哪里、怎样跨领域协作，以及缓存、投影和健康信息怎样恢复。各表的具体结构由各领域的 Design 说明；本篇的作用是防止页面、脚本或新服务越过负责者直接写入别人的数据。

## 从一个用户操作理解所有权

用户在 Resident 页面发送一条消息，随后会涉及三类数据：

- SocietyService 保存 Resident 的身份、它所在的 Lineage，以及这条输入的处理状态和对话事件。
- ExecutionService 保存这次模型执行的请求、租约和终态。
- ResourceService 保存 Resident 在资源目录中的条目，供搜索和资源页面使用。

这些记录用同一个稳定 ID 关联同一个业务对象，但含义不同；每个领域只解释和修改自己的那部分。

## 必要概念

- **负责者（owner）**：唯一有权校验并修改某项数据的组件。数据存在哪个 schema，不决定它由谁负责。
- **事务**：一组要么全部提交、要么全部回滚的数据库操作。一个领域的事务只修改自己负责的数据；跨领域的流程靠待发件箱、幂等命令或重新查询协调，不能借共享数据库连接绕过对方的接口。
- **投影与缓存**：投影是从权威数据整理出来的查询或显示视图；缓存是可以丢弃再重建的加速副本。来源指纹是投影用来判断源文件是否变化的摘要。
- **revision、游标与待发件箱**：revision 是当前记录的版本号；游标是有序事件流中的读取位置；待发件箱是与领域事务一起写入、随后跨边界投递的待办记录。
- **结构版本标识**：各数据所有者记录的描述性格式或迁移信息。标记可缺失或与代码常量不同，不证明功能不可用，也不作为启动条件。LineageData、AgentData 与 Scheduler 的实际读写合同分别见 decision_71aa039e3211、decision_b1ab45c4b3ec 和 decision_8ac0b5a6c0e5。
- **实时健康**：直接探测进程、连接或队列当前是否正常得到的瞬时结果；它不同于数据库中的业务状态，也不同于发布激活写出的 receipt 与激活记录。

## 数据负责者地图

| 负责者 | 负责的数据 | PostgreSQL schema | 访问入口 |
| --- | --- | --- | --- |
| ResourceService | 统一资源地址与解析、资源登记、资源索引、权限系统（权限实例与模板）、资源内容变化记录 | `resource_dev` 与 `resource_release`（按实例，由资源服务单元的 `PORTAL_RESOURCE_DATABASE_SCHEMA` 指定，在本进程运行 ResourceService 时必须设置；其他进程未设置 `PORTAL_RESOURCE_SERVICE_MODE` 时都是实例资源服务的客户端，不建立自己的资源索引）、`permission`（Dev 与 Release 共用）、`resource_content_changes` | ResourceService 的查询、读取、登记、修改和资源动作 |
| AgentData（由 ExecutionService 负责） | Agent 目录、Provider 会话绑定、消息分段与完整对话内容；对话的用户消息数、最近活动和本人请求直接从对话消息只读统计，不另存投影 | `agent` | AgentData 领域接口与受控投影（decision_b1ab45c4b3ec） |
| ExecutionService | 执行请求、执行进程、租约、调度与容量、token 用量、执行账号用量、Harness 冷启动提示与工具产物保留 | `agent`、`execution_runtime`、`execution_account_usage` | ExecutionService 的命令、查询、领取与完成 |
| SocietyService | Lineage 定义与运行状态、Resident 身份与成员关系、对话状态与事件、生命周期操作、资源投影待发件箱 | `society`（LineageData，见 decision_71aa039e3211）、`service_invocations`（交给 Resident 的业务调用） | SocietyService 的指令与 Domain RPC |
| 全局 Function Block 与脚本执行 | 全局定义、内置安装状态；脚本运行、工作进程租约 | `function_blocks`、`script_runs` | 各领域接口；Function Block 内容按已有定义契约校验 |
| Portal Web 账号领域 | 用户资料、密码散列、Passkey、两步验证、重置与邀请令牌、登录尝试、尚未启用登录的登记人员、Agent 访问令牌 | `portal_identity`；账号登记统一保存，登录资格独立判断；密码、邀请、访问令牌、Passkey 与两步验证仍有各自的凭证边界 | 各身份存储；数据库凭据只有服务账号可读 |
| Portal Web 界面状态 | 界面关联、用户偏好、收藏、Paper 收藏、全站的阅读状态（谁读到了哪里） | `portal_ui`；关联、偏好、收藏分别保存；阅读状态表是全站共用的基础设施（decision_a09704861d9f） | 界面状态、用户偏好与阅读状态接口 |
| WALL | 工程、任务、讨论绑定 | `portal_wall`；工程、任务、讨论分别保存；阅读与审核状态记在全站的阅读状态表，清理由统一任务承担 | WALL 的命令与查询 |
| Notice Board 与聊天室 | 帖子、回复、精华、人类通知（已读记在全站的阅读状态表）；聊天室、成员、逐用户状态与投递（消息由 AgentData 保存） | `portal_notice`、`chatrooms` | Notice Board 后端与聊天室后端（decision_a6bebf4ac283） |
| 语义搜索与文章构建 | 搜索任务、冻结的执行输入；文章构建设置、报告与日志 | `semantic_search`、`article` | 搜索与文章领域接口；资源索引读取领域当前状态 |
| Workbench 投影领域 | 页面定义与绑定、源码版本、发布指针、生成记录、按用户隔离的页面状态 | `workbenches` | 投影领域接口；页面定义同时通过 ResourceService 暴露统一资源入口（decision_f67ae5e70793） |
| 全站任务（公共任务代码；每种任务由声明的负责者执行） | Business Task 的任务行：种类、负责者、对象、状态、进度、租约、期限、尝试与错误；扫描者租约 | `business_tasks` | 各领域经公共任务代码写自己负责的种类（decision_86721bb4e8c8） |
| 各拥有服务的指令内核 | 该服务执行的指令记录 | `web_instructions`、`resource_instructions`、`execution_instructions`；SocietyService 的记录在 `society.instruction_executions` | `GetInstructionExecution`（decision_898b8911a2ff） |
| 外部文件的负责者 | Provider 自有会话、Resident 工作文件、知识正文、附件、登记定义和引导配置 | 各自的文件位置 | 各自的文件协议；Portal 不把它们当作自己状态的副本 |
| 浏览器标签页 | 当前选择、未提交的输入和正在显示的投影 | 浏览器内存或受控的本地状态 | 页面脚本 |

测试设置 `PORTAL_DATABASE_NAMESPACE` 后，所有 schema 名加上这个前缀，测试数据与正式数据分开。共享同一个 PostgreSQL 实例不授予跨领域的写权限；领域接口仍是访问边界。Dev 与 Release 两个实例共用 LineageData、AgentData、执行数据和资源登记（`resource_registry`），资源索引则按实例分开保存。

## 设计点

- **Portal 依赖的数据都在 PostgreSQL 中，`/share/Meta` 已于 2026-10-13 删除。** `/share/Meta` 是 Portal 使用数据库之前存放登记和状态的位置；其中的数据已迁入负责者的 schema（见“从 `/share/Meta` 迁入数据库的数据”）。新增的登记和状态同样写入负责者的 schema，不在文件系统中另建登记目录。
- **负责数据的组件不因存储位置变化而改变。** 新建表、移动文件或复用稳定 ID 都不改变负责者；只有领域契约明确迁移、并提供恢复方案时，负责者才改变。
- **修改数据必须调用负责者的接口。** Portal Web、后台脚本和其他服务不直接更新别的领域的表；负责者的接口负责权限、输入规范化、版本冲突、通知和一致性。
- **查询副本能从权威来源重建，不能反向覆盖来源。** 搜索索引、页面摘要和聚合状态可以跨领域组合，但必须能追溯到权威来源；过期时失效并重建。
- **服务和扩展按《Portal 状态协议》接入共有机制。** 变化通知、变化流水、阅读状态、删除、幂等、待办、锁和元数据全站各只有一种做法，由公共代码提供，各领域不另建同类的表或轮询循环（decision_a09704861d9f）。
- **一个事务只修改一个领域的数据。** 涉及另一个领域时，先提交本领域的数据，再用待发件箱、稳定幂等键或可重复的查询推进外部动作。全站共用的基础设施是例外：统一任务表、变化表、阅读状态表、删除记录和指令回执由公共代码维护，各领域在自己的业务事务里经公共代码写入；这些表只记“还欠着一件事”“哪些对象变了”“谁读到了哪里”“哪个对象被删了”“请求是否已处理”，业务事实仍在领域自己的记录里（decision_a09704861d9f、decision_86721bb4e8c8）。
- **变化通知随事务送达。** 负责者在推进版本或修改对象的同一个事务里发出变化通知，提交时送达、回滚时不发，读取方据此让缓存过期；通知队列满会让提交失败，由运行维护监视。浏览器的 NATS 扇出在提交之后尽力发送，接收方通过当前查询或定期协调恢复（decision_a09704861d9f、decision_abaedeefca6f）。
- **由一个事实决定的状态和这个事实在同一个事务里写。** 同一领域里，一条记录的变化决定另一条记录该处于什么状态时，两者一起提交，不留到提交之后再补。例如组结束时它的成员、执行结束时它的输入、输入结束时随它借出的临时凭证。
- **事务之外必须完成的后续工作，在事务里留一条持久待办。** 调用另一个服务、写文件、发外部消息这类不能放进本领域事务的工作，与事实一起写入待发件箱、工作行或操作日志，由协调者按租约认领，完成后确认，失败时重试或明确记为失败。提交后回调、解锁后回调、进程内队列和后台线程都不承担这类工作。
- **提交后回调和吞掉的错误只用于丢失也无妨的事。** 变化通知、唤醒、缓存失效、显示装饰和读取失败时的降级可以尽力而为；会写入存储状态的步骤失败时，要么让事务回滚，要么由持久待办重试。
- **每个非终态都有终点。** 处于排队、运行、确认中的记录要么带租约和期限，持有者失联或超过期限时由协调者重新执行或判为失败；要么是明确在等人或外部回应的状态，能被列出和处置。
- **读取不改写存储的状态。** 读取按存储的状态回答；存储状态与事实不一致时，由负责者的协调流程修正存储，不在每次读取时另外推算一个答案。
- **指令的提交状态如实记录。** 负责者在第一次提交之前失败，记为未提交，调用方可以直接重试；结果确实未知时，负责者按幂等键提供核对，不让同一个键永远读回同一次失败。
- **健康检查只观察，不修复。** 健康接口只读取并报告结构版本、连接、队列和工作进程状态；租约恢复、超时推进和投影重建由显式的维护流程执行，系统不会因为被监控而改变业务结果。
- **能连接内部 socket 不等于有权访问所有对象。** 带用户语义的方法仍把可信的调用者身份交给负责者鉴权（decision_96a887d83e8a）。
- **浏览器状态不是服务事实。** 按钮是否可用、卡片颜色和当前筛选只是页面投影；服务收到命令后按自己的当前记录重新校验。

## 跨服务的会话与执行数据

- **Provider 会话绑定由 ExecutionService 的 SessionManager 负责。** 绑定的建立、迁移、条件替换、恢复和释放都经过 SessionManager 的接口；AgentData 存储提供事务和持久约束。SocietyService 只决定业务上何时 Fork、重启、清空和清理。SessionManager 在本机提供受信任的入口，在调用方进程中执行短 AgentData 事务；ExecutionService 的会话 RPC 调用同一套实现。SocietyService 的短状态提交使用这个本机入口，不直接组合底层表操作。跨数据库保存身份失败时，以替换回执和当前 Provider 会话引用作为条件补偿，旧回执不能回滚或删除新绑定；慢的 Provider 工作在状态锁之外执行。
- **Provider 是否已经接受某条输入，由 ExecutionService 判断。** 执行事件的处理器在收到接受事件时保存对应执行与 Agent 的 Provider 轮次身份，并通过统一的查询提供结果。SocietyService 不解析执行表的列来另立判断；没有记录或存储不可读时按“未确认”处理。
- **执行内容的规范解释属于 ExecutionService。** 执行事件的转换接口负责规范活动、完整输出文本、事件身份和终态；执行结果、活动存储和 Lineage 的对话投影都读取这份结果。页面只对副本做摘要、截断或流式尾部显示，界面的字符预算和显示数量不影响执行内容的保存与重放。技术日志的保留期与总量由存储的负责者管理，已经丢失的历史内容按未知处理。
- **Harness 配置、技术性的自动续跑、恢复检查点和预算属于 ExecutionService。** SocietyService 保存业务输入、协作状态与执行关联，消费执行终态，不另存一套 Harness 的失败续跑状态；业务上何时开始、取消、继续或按 Lineage 重试，由 SocietyService 决定。

## 为什么按领域分区

每个领域的变化原因不同：接入新的资源类型改变 ResourceService；Lineage 定义和对象代次的规则改变 LineageData；租约与执行进程协议改变 ExecutionService。各自分区之后，一类变化通常只需要一个服务迁移和验证。

分区也隔离故障。ExecutionService 暂时不可用时，资源浏览照常工作；资源索引重建时，Lineage 的当前状态仍可查询。Portal Web 把依赖服务的失败只反映到相应的页面区域或请求上。

## PostgreSQL 的共同使用方式

### 连接由公共访问层统一管理

领域通过 `management_common.portal.database.portal_database(schema=...)` 取得绑定统一连接地址和自身 schema 的 `PostgresDatabase` 对象（`management_common/postgres/database.py`），不在存储类、页面适配器或脚本中另建连接池。公共访问层负责：

- 管理有界的连接池：池按进程和 schema 共享，按需建立连接，容量由 `PORTAL_POSTGRES_DOMAIN_POOL_SIZE` 决定（默认 8）。该值是每个池的上限，不会预先创建全部连接；不同进程和 schema 的潜在连接数会叠加。`PORTAL_POSTGRES_POOL_MAX_IDLE_SECONDS` 是空闲回收检查的周期（默认 1 秒），驱动每周期最多缩减一个连接，不能将它解释为所有空闲连接的最长保留时间；
- Lineage 只读子进程启动时只绑定领域接口，第一次实际查询才初始化存储。同一进程、同一数据库地址下的各 schema 共用一个有界物理连接池，最小容量为 0、最大容量为 2；领域显式参数不能放大这个上限。查询结束后归还连接供后续请求复用，默认空闲回收周期为 30 秒，可由 `PORTAL_POSTGRES_POOL_MAX_IDLE_SECONDS` 覆盖。物理连接首次借出或切换领域时绑定目标 schema，同一领域连续借用沿用已绑定的路径。事务内的局部路径在事务结束时恢复；独立事务保持各自提交、回滚和快照边界，复用物理连接不合并领域事务。普通服务进程仍按进程与 schema 管理连接池，默认空闲回收周期为 1 秒；
- 给每个连接设置 `application_name`，标明 Portal 实例、schema（只读共享池标为 `read`）和进程，便于运维定位连接来源；
- 读写都在显式事务中进行：正常退出时提交，异常时回滚，退出时归还连接；
- 遇到死锁、锁等待超时或序列化冲突时，在 10 秒内按 5 毫秒起、最多 100 毫秒的间隔重试整个事务；
- 同一调用链嵌套写入时复用外层事务。

领域存储自己负责 schema、表结构、SQL、数据约束和业务事务的范围；它们可以封装公共访问层并指定池大小、隔离级别和行映射，但不直接创建数据库驱动连接，也不复制提交、回滚和归还逻辑。复用公共访问层不授予跨领域写表的权限。

直接创建连接的例外是几类专用连接：每个进程经公共监听模块共享一条专用于 LISTEN 的自动提交连接，调度器和对话转发按通道订阅；Effect 激活处置经 PostgresDatabase.advisory_lock 持有跨事务的会话锁；分发（distribution）挑选数据时读取一致快照的只读连接；以及安装器与迁移脚本自己的连接。宿主机脚本用 `management_common.postgres.configuration.host_database_url()` 取得站点数据库地址：未设置 `PORTAL_DATABASE_URL` 时从 `portal-postgres.env` 读取。测试 `tests/core/management_common/test_portal_database_factory.py` 检查各领域都通过公共入口取得数据库对象；新增领域存储须满足同一约束。

本站 PostgreSQL 默认记录超过死锁检测间隔的锁等待，默认锁等待上限为 30 秒。需要不同等待上限的维护操作在自己的会话或事务内设置。

### 按业务身份存储状态

账号、界面状态、WALL、Notice Board、聊天室、脚本与全局 Function Block 使用各自领域的表。主键表达真实业务身份，稳定字段使用具名列，多值关系单独成行。例如收藏以“用户、界面、资源 ID”为主键，阅读状态以“读者、对象”为主键（decision_a09704861d9f）；一条已读更新只修改目标那一行。身份、凭据和账号相关变更在身份领域事务中完成，一次性凭据只能成功消费一次。

`DomainDatabase` 复用公共连接层并提供领域 DDL 初始化与事务锁；`relational_rows` 只做已声明字段的差异写入，不定义业务字段、不接收任意扩展对象。小型聚合的兼容接口可以在内存中组装对象，但数据库按领域表保存，未知字段拒绝写入。JSON 用于有明确契约的配置、输入、报告或界面偏好，不重复保存已成为列和关系的数据。

资源登记仅保留注册事实与当前同步所需来源信息。搜索任务/输入与文章构建设置/报告由各自领域保存；完成的一次性迁移计划、回执、旧 ACL 文档被清理。删除对象时写一条删除记录（`resource_registry.deleted_identities`，主键为种类和 ID），阻止 ID 重用，不保留整份历史快照（decision_a09704861d9f）。

权限系统在 schema `permission` 中分表保存树节点（含物化路径）、权限表项、修订号、实例状态、模板，以及创建者、管理员、Family steward 等事实（decision_b820faf42218）；Execution 的日常维护删除到期的临时凭证。Workbench 将页面元数据、拥有者、项目和绑定分开保存，当前与已发布版本指针继续指向明确源码版本。Resident 摘要目录不再复制整份元数据；Harness 冷启动提示归 execution_runtime，工具产物按保留期清理。

结构化业务记录与时间字段由各自领域保存。运行代码按实际用到的字段和约束执行对应操作，不在启动时要求整个数据库与一份结构清单完全一致。一次性迁移脚本和对应测试在所有目标安装完成切换后删除。

这些状态只从数据库读取，不保留旧 JSON 文件的回退、双写或启动导入；数据不可读时明确报错，不会把损坏的数据当成空状态覆盖。以下由 Portal 写入的状态同样只保存在 PostgreSQL：模型接口登记与 Relay 调用项（`model_apis`）、Paper 评审、笔记、后台任务记录与精选会议（`paper`）、Telepus 联系人（`telepus.telegram_contacts`，表位于 Telegram 程序的 schema，由 Portal 独占写入）、Pulse 公开记录（`portal_pulse.publications`）和访问审计（`portal_identity.access_audit`）。Portal 进程之外读取这些表的守护进程（Claude Code、Kimi Code、Telegram 程序、Breakglass Worker）从 `portal-postgres.env` 取得数据库地址，只读查询。两步验证的加密密钥和登录会话的签名密钥保存在单独的受限文件中，不写入数据库。


资源登记先验证领域约束，再比较规范化后的持久文档。相同的 JSONB 值沿用当前修订，保留集合修订和目录依赖投影。文档值发生变化时，文档和依赖投影在同一事务内提交。删除身份检查也适用于重复保存。

### 业务记录与绝对时间

Paper 的 `reviews`、`notes`、`review_jobs`、`deep_read_jobs`、`exp_jobs`、`collector_jobs` 以明确身份列、业务字段和时间列保存，不使用通用 record_json 或列表 position。Review task 以 review_id 引用长期产物；读取接口组装结果，不复制正文。Paper 及其搜索记录没有 1000 条或其他数量裁剪；分页限制只影响一次返回量。

模型 API 的可查询配置存入 `model_apis.apis` 具名字段；模型集合、默认参数和请求头具有明确语义，使用 JSONB。`model_apis.routes` 以 (backend, route_id) 为主键，通过 api_id 外键选择唯一登记。API 的展示顺序不参与路由，绑定缺失或 API 禁用时明确失败，不能改选首个启用项。

Chatroom 按房间、成员、阅读状态和投递分别保存；子表通过外键关联 rooms。事务按当前房间、用户或投递的职责范围读取和更新，保留消息及其预览、提醒的跨 schema 原子提交，不加载和重写全部聊天室。成员没有顺序字段。

SQL 中表示绝对时刻的字段统一使用 TIMESTAMPTZ；没有时间使用 NULL，Unix epoch 0 保留为有效时刻，只有业务明确规定的历史缺省零值在迁移时转为空。接口通过领域范围转换为既有 UTC ISO 字符串或明确单位的数值；秒和毫秒显式区分。Effect 运行摘要读取 Trigger Path 步骤的完成时间时，同样在摘要接口转换为 UTC ISO 字符串，使含运行摘要的完整 Lineage 可直接序列化。日期、时长、序号和计数保持各自类型，不作为绝对时间转换。SQL 微秒精度不承诺保存浮点数中的亚微秒尾数。

首次部署可以由负责者创建所需对象；现存数据库不以全库表、列、索引集合相等为初始化前提，不在普通业务请求中反复 ALTER 历史结构。需要转换数据的操作由负责者提供明确迁移。

### 任务与认证记录的字段边界

`workbenches.generations`、`semantic_search.jobs`、`portal_identity.agent_tokens` 使用具名字段保存各自身份、状态和关系；可变计划、结果、回执等内容限定在各自明确命名的 JSONB 字段中，不接受通用扩展容器。搜索 ID 全局唯一，搜索任务不复制调用领域的记录，数量与格式常量由读取接口投影。`society.residents` 不逐行保存格式版本。

这组结构已经迁入具名领域表，不保留旧通用记录的运行时双写或回退。后续结构迁移由对应存储负责者提供并校验：预演完整执行并回滚，正式转换保持原身份与内容；未定义字段或身份冲突使整笔回滚。Dev 与 Release 共用数据库，迁移与两侧代码必须协调切换，不能在转换完成前暴露新结构读取。已完成的一次性迁移脚本不是当前业务或恢复入口。

## 跨领域变化流程

以 Resident 的资源投影为例：

```mermaid
sequenceDiagram
    participant L as SocietyService
    participant D as LineageData 事务
    participant O as 待发件箱投递器
    participant R as ResourceService
    L->>D: 提交 Resident 数据与待发件箱记录
    D-->>L: 同一事务成功
    O->>D: 按租约领取待投递的版本
    O->>R: 按稳定 ID 写入资源投影
    R-->>O: 成功或明确失败
    O->>D: 按版本与 lease_token 确认或安排重试
```

原子性只到 LineageData 为止，ResourceService 的写入是一次独立的调用。重复投递按稳定的 Resident ID 和目标版本合并；失败的记录保留，恢复后继续（decision_71aa039e3211）。

模型执行与协作状态也按同样方式分开：ExecutionService 独立负责请求和租约，SocietyService 可以保存 Resident 当前关联执行的投影。投影延迟不改变执行事实；执行详情仍由 ExecutionService 回答。

## 提交之后的后续工作

一次修改提交之后，常常还有别的事要做：让依赖它的记录跟着变、通知页面、调用另一个服务。每一件按“丢了会怎样”选择做法：

| 后续工作 | 丢了的后果 | 做法 |
| --- | --- | --- |
| 同一领域里由它决定的状态，例如组结束时成员的终态 | 成员永远停在排队中 | 放进同一个事务 |
| 另一个领域或外部的动作，例如把 Resident 投影写进 ResourceService、发一条外部消息 | 对方的记录或消息永远缺失 | 同一个事务里写一条持久待办，由协调者执行 |
| 只影响观察的动作，例如浏览器刷新 | 页面晚一点刷新 | 提交后经 NATS 尽力发送；缓存失效和唤醒等待者用随事务送达的变化通知（decision_a09704861d9f） |

持久待办的执行者按租约认领一条待办，完成后在负责者的事务里确认（Business Task 的任务行确认后永久保留，作为历史）；执行失败时记下错误和下次重试的时间，超过期限或遇到不会自愈的错误时，把待办和它对应的业务记录一起记为失败。进程在执行中途退出，租约过期后由另一个执行者接着做，所以执行步骤要能重复执行。

后台持续推进的工作（论文摘要、精读、评审、资产生成、WALL 任务、工作台生成、语义检索、工作摘要、脚本运行、执行结束事实的分发、资源的创建和登记、目录清理、外部消息发送等）都是 Business Task，写成全站同一张任务表里的一行（decision_86721bb4e8c8），记录种类、负责者、对象、状态、进度、持有者、租约到期时间、期限、尝试次数和最近的错误；功能表只保留业务结果。每个负责者（SocietyService、ResourceService、ExecutionService、Web）按租约选出一个扫描者，只读取自己负责的未结束任务行，租约过期的重新执行，超过期限的由负责者判为失败并说明原因，没有处理方的任务同样到期判为失败。执行位按负责者分开。任务的状态以这一行为准，线程是否存活只影响租约能否续上。

这些做法不把慢的工作放进事务。事务里只增加几行小记录：依赖的状态通常是几行更新，一条待办是一行插入。网络调用、模型调用、文件遍历和等待外部回应都在事务之外，由待办驱动。为了不让锁等待变长，还保持以下写法：

- 锁按对象加，不用覆盖整张表或整类对象的全局锁，固定键的全站锁只用来保护全站唯一的一份东西（decision_a09704861d9f）；同一个事务要锁多行时，按固定顺序（例如按 ID 排序）加锁，避免互相等待成环。
- 删除牵涉大量对象时（例如一个 Lineage 的图有上万行），同一个服务里的子行随主行在一个事务里级联删除；其中的 Resident 在同一个事务里各写删除记录、删除身份行，它们和这个 Lineage 在其他服务里的清理由这次删除的清理任务推进（decision_a09704861d9f）。其他牵涉大量对象的修改分批处理，每批一个事务，进度记在任务里。
- 事务从开始到提交之间只做数据库工作，不在持锁期间等待其他服务、文件或线程。
- 扫描者按索引只取到期的未结束行，不为了找工作而遍历全部业务对象。

## 文件数据与数据库投影

一部分资源正文和登记信息来自共享文件。文件的负责者用稳定的锁完成“读取、修改、写回”，再用同目录的临时文件原子替换目标。Portal 之外的工具也可能写这些文件，所以资源索引不能只依赖进程内的通知。

文件观察器把路径变化交给资源适配器，适配器重新读取、校验和鉴权后更新 ResourceService 的投影，并保存来源指纹；漏掉事件时由定期协调比较指纹，进程重启时再扫描一次。观察流程见 decision_f55bac7fc199，共享文件的锁和原子替换见 decision_0e043d5f81be；两者都不改变文件数据的负责者。

## 从 `/share/Meta` 迁入数据库的数据

Portal 原先放在 `/share/Meta` 中的登记和状态已经迁入 PostgreSQL，运行路径不从旧目录回退、双写或自动导入。迁入数据库是历史来源，不表示所有数据现在都属于 ResourceService 的登记文档：资源描述由 ResourceService 管理，Article 编译设置与报告、语义搜索任务已由具名领域表管理；Project 等登记仍由其正式负责者按登记协议访问，不能由旧目录位置推断新的写入权限。当前所有权以上文“数据负责者地图”和对应领域规范为准。

`resource_registry` 只承担仍由登记协议管理的文档与修订，不是跨领域通用状态容器。旧文件和旧一次性迁移脚本不作为当前的查询、写入或恢复入口。

Article 编译出的 PDF 与 LaTeX 缓存可以随时重新编译，不属于登记数据，保存在实例的编译缓存目录（默认为实例 `cache/` 下的 `article_builds/`）。

Resident 删除时写一条删除记录并删除身份行，对话、Agent 与 Trace 保留（decision_0f57656a2acd、decision_a09704861d9f）。

2026-10-13 检查确认 Portal 代码与运行进程、共享 Skill、共享 Agent 和备份服务都不再读写 `/share/Meta` 后，整个目录已删除（weihao 2026-10-13）。删除时目录里只剩已迁移数据的旧副本、旧的 `agent_port` 包、`knowledge_board`、`project_board`、`todo_board` 等旧看板代码，以及 MindFlow 排版用的 `mindflow_tags.typ`；需要查看时从 2026-10-12 的 content 备份快照恢复。Host 属性文件中指向 `agent_port` 的入口同日删除，Agent 读取 Project 与标签登记使用 HATG ISA `GetProject`、`GetKnowledgeTags`。Project 登记中的 `tag_vocab` 是全部 Project 共用的知识标签，用 `GetKnowledgeTags` 与 `UpdateKnowledgeTags` 读取和修改（decision_6591e7793116），`add-mindflow-tag`、`rename-mindflow-tag`、`delete-mindflow-tag` 使用这两条指令；Project 改名使用 `RenameProject`，`rename-project` 调用这条指令。

## 结构版本的权威来源

各领域存储规范说明实际使用的字段和约束，本篇不复制会独立过时的版本表。AgentData 见 decision_b1ab45c4b3ec，LineageData 见 decision_71aa039e3211，Execution 调度见 decision_8ac0b5a6c0e5；资源索引和登记由 ResourceService 负责。数据库元数据中的版本标签可以作为观测信息，不能单凭标签判断兼容性或阻止服务启动。

版本标签相同不证明表结构、数据完整性、进程在线或业务一致。标签不同或缺失也不证明这些功能不可用；能力与故障由负责者的实际读写、约束和实时观察反映。

### 启动与局部结构差异

启动和第一次打开存储时，不扫描整库来证明表、列、索引或触发器集合与代码清单完全一致，也不要求数据库版本标签等于当前编号。新增可选功能所需的字段、额外表或索引，不应使无关列表、对话、资源读写一并停止。

空分区可以在责任方事务中创建首次使用所需结构；已有分区保留其数据、额外对象和真实元数据。字段有明确业务默认值时，由相应读取者处理缺省，例如未配置的汇报策略解释为 off/medium。实际写入需要某列时，由该功能明确升级或返回可定位的错误，不把失败伪装成保存成功。必要业务表缺失、连接失败和事务约束冲突仍如实暴露。

版本标签的观测读取不是就绪前提；健康接口不能因只缺描述性版本记录就判整个数据库不可用，也不为显示“兼容”而重写标签。并发修改的 revision/CAS、租约归属、权限验证和固定内容摘要继续服务于各自实际操作，它们与数据库结构标签具有不同职责。

## 状态、投影与健康的区别

| 信息 | 负责者 | 是否持久 | 恢复方式 |
| --- | --- | --- | --- |
| 领域当前状态 | 相应的领域服务 | 是 | 从领域数据库或共享文件读取 |
| 搜索与页面投影 | 投影的生产者 | 通常是，或可缓存 | 从权威来源重建 |
| NATS 变化通知 | 通知基础设施 | 否 | 重连后重新读取快照 |
| 浏览器当前视图 | 标签页 | 否 | 重新请求页面或数据 |
| 激活 receipt 与激活记录 | 配对运行时的激活任务（`scripts/tfi_development_runtime.py`） | 是，每次激活一份 receipt，`runtime/development-activation.json` 保存最近一次成功激活 | 与实时健康一起解释 |
| 实时健康 | 被探测的组件 | 瞬时 | 每次重新探测 |

结构版本、激活记录和服务实时健康的区别见 decision_99bb5dc0f96b；本篇只规定它们不能互相替代。

## 故障与恢复

| 故障 | 影响范围 | 恢复方式 |
| --- | --- | --- |
| 数据库锁冲突、死锁或序列化冲突 | 当前事务等待或失败 | 公共访问层在 10 秒内重试；仍失败时调用方收到明确错误 |
| 领域服务进程停止 | 该领域的查询和命令不可用 | 服务重启；实际依赖尚未恢复的功能返回明确错误，Portal Web 显示 503 或状态卡片 |
| 跨领域投递失败 | 目标投影延迟 | 待发件箱保留最新版本，租约过期或退避后重试 |
| 提交后的后续工作失败，或进程在提交与后续工作之间退出 | 依赖的状态或外部动作延迟 | 持久待办保留，协调者按租约重试；超过期限时连同业务记录明确记为失败 |
| 执行后台任务的进程退出 | 任务暂停 | 租约过期后由扫描者重新执行，超过期限判为失败 |
| 通知丢失 | 页面发现变化变慢 | 重新查询、定期协调或实时连接重连时的快照 |
| 文件事件遗漏 | 由文件派生的投影过期 | 来源指纹协调和启动扫描 |
| 浏览器刷新中断 | 单个标签页显示旧值 | 实时连接重连或刷新页面 |
| 结构标签不同或缺失 | 描述性元数据与当前代码不同 | 不据此停止服务；按具体功能实际使用的字段处理 |
| 具体功能的必要字段或约束不可用 | 对应读写不能完成 | 该操作返回真实错误，按负责者提供的局部升级或修复处理 |

## 跨服务的读写与事务边界

Society 通过 ExecutionService 的签名 agent_data.chat_read 读取消息、分页与活动，通过 agent_data.context_read 读取上下文与投递快照。消息追加及分组、消息更新、资源变更回执和上下文重置由 Execution 的命名命令写入。追加消息时，分组与可显示消息的投影在同一个 AgentData 事务内提交。Society 与 Execution 的提交靠消息 ID、操作回执和重放协调。Provider 会话绑定继续使用上文规定的 SessionManager 条件更新与补偿。

Society 在事务外通过 ResourceService 签名接口查询 Workspace 路径、生命周期、创建记录与 Project 登记事实。在创建、移动、删除和改名的业务事务内，Resource 的领域库可以使用调用方当前的数据库连接，锁住相关对象并写入其负责的记录。Project 删除在同一事务移除登记、写删除记录并处理 Workspace；改名只更新存活描述中的 Project 关系。协作投影在发布与当前业务状态一致的描述前，核对并锁住相应身份和归属。权限库根据调用主体、动作与对象判定授权。

知识页面的修改经 HATG 内核取得统一幂等回执，资源目录语义检索、知识图、Article 条目、详情文件写入及删除由 ResourceService 执行。语义检索重放读取已创建的任务。个人入口标题只向 Web 服务提供属主和候选标题，再由 Web 核对当前入口；磁盘诊断只取活动 Workspace 的路径。知识归档经登录用户的 DeliverMessage 送到应用目标 knowledge_archive，由归档 Resident 调用正式资源指令，页面读取本次输入的对话。收藏展示使用权限库与资源解析接口；Google 设备状态和传输信息由设备工具提供，Web 管理终端与页面缓存。


### 使用调用方连接的领域接口

| 调用处 | 必须保留的事务语义 |
| --- | --- |
| Society 接纳输入与预留 Execution | 持 Resident 工作行锁，将 Execution 预留、输入和重试关系、队列与工作一起提交。未提交的工作及其预留一同撤销。 |
| Trigger Path 建立与结算 | Execution 的 transaction_facts 视图和重试关系使用当前图事务的连接，能看到本事务新写的关联。Watch 分页使用可重复读快照。单条 SQL 联查的失败通知、恢复和进度投影只享有该语句的可见性。 |
| 准备输入与签发授权 | 准备输入在消息身份锁下查重。授权签发持任务生存期锁、工作锁及执行行共享锁，并核对已接纳输入或 Provider 确认追加的来源，直到授权写入提交。原始正文通过 AgentData RPC 读取。 |
| 创建、Handoff 与目录移动 | Creation 持有本进程 writer 身份与数据库会话锁，文件和 Git 先写入 staging；登记与创建完成共同提交。Handoff 在复制、登记及清理时复核当前会话。移动后修复 Git 元数据与 Provider 会话路径由 move journal 记录并重试。文件操作可跨多个数据库事务。 |

## 新增数据时的归属检查

新增字段、表或缓存之前，先回答：

1. 这项数据由哪条业务规则解释？
2. 哪个组件是唯一的负责者？
3. 调用方通过哪个查询和命令访问它？
4. 版本冲突、权限拒绝和不存在分别怎样表达？
5. 是否需要与负责者的其他表在同一个事务中提交？
6. 跨领域的结果用待发件箱、幂等操作还是重新查询协调？
7. 哪些值只是投影或缓存，怎样重建？
8. 健康检查、维护流程和用户操作分别会做什么？
9. 是否通过公共访问层取得数据库连接，领域是否只保留自己的 schema 与业务事务职责？

答案明确之后，再选择 PostgreSQL、共享文件或内存结构。存储方式服务于负责者对持久性和并发的需求，不能代替所有权设计。

### 格式标签与实际兼容性

当前生产者输出完整的 `tfi.*` 格式名与版本。各篇接口示例应使用其生产者当前输出的结构名；这不要求改写已有记录。`management_common/format_tags.py` 的 `schema_matches(actual, expected)` 保留精确比较语义，供确实需要区分协议解释方式的调用方使用；它不是所有读取入口的前置条件。只消费相同实际字段的配置、登记、执行输入和诊断记录，不因格式标签缺失或不同拒绝。涉及签名验证、身份解析或不同协议形状的分派仍由其所有者按真实语义核验，不因本规则放宽。任何路径都不为通过检查而改写输入、指纹或幂等身份。DSH 原生桥接协议使用 `tfi.native-agent.v1`（decision_276105b5d67b）。持久恢复记录、历史签名和外部 Provider 协议继续由各自所有者校验。
