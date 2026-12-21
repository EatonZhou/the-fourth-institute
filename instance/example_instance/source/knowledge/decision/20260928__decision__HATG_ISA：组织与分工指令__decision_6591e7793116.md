---
kb_id: decision_6591e7793116
type: decision
project: AI员工
created_at: '2026-09-28'
version:
  number: 60
  created_at: "2026-09-28T10:45:00Z"
  created_by:
    user: "weihao"
    agent: "resident_2a1fc6cd272d"
  updated_at: "2026-12-13T08:01:27Z"
  updated_by:
    user: ""
    agent: "resident_9edb49ed68fb"
importance: 8
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/tools/application_targets.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/application_target_configuration.py
  related:
  - decision_2fe6fd5367fb
  - decision_46c37026e8ea
  - decision_4648f7fa3295
  - decision_898b8911a2ff
  - decision_3e07c6d35cac
  - decision_6fc653d55c79
  - decision_eb066fbea4ed
  - decision_8fe87d812a4c
  - decision_4637ca4a69e2
  - decision_b820faf42218
  - decision_600ae27b0538
  supersedes: []
  derived_from:
  - decision_898b8911a2ff
  - thinking_ca8f397a47de
---
# HATG ISA：组织与分工指令

组织与分工指令处理 Lineage 之间和 Portal 全局的组织关系：创建和管理 Project、在 Lineage 之间迁移 Resident 或一组对象。单个 Lineage 内部的增删改使用 Lineage 定义指令（decision_4637ca4a69e2）。所有指令共同遵守的调用格式、执行流程和错误语义见 decision_898b8911a2ff。

## 操作的对象

- **Project**：一个项目，拥有稳定的项目 ID、类型（`company`、`academic`、`personal` 或 `other`）、状态、截止日期、标签、说明和位于 projects 区域 `<项目 ID>/` 的项目目录。项目目录包含知识库、源码等种子目录和一份自由撰写的摘要 `summary.md`。见 decision_4648f7fa3295。
- **Principal 层级**：Portal 按 Portal Admin、User、Project、Lineage、Resident 五层组织持续协作。Project 层 Lineage 由 Project Resident 担任 Leader，并引用同项目各子 Lineage 的 Leader。层级在 Lineage 和 Resident 创建时确定（CreateProject 建立 Project 层 Lineage），没有事后修改层级的指令。层级规则与导航见 decision_3e07c6d35cac。
- **跨 Lineage 迁移**：把一个 Resident，或一组对象（Resident、组件及它们之间的连线），从一个 Lineage 移到另一个 Lineage，保留身份、会话和运行游标。迁移是可恢复的操作，有自己的操作 ID。
各应用通过自己的结构化配置选择接收 Resident 或 Lineage。语义搜索、资源聊天、摘要和 TAU 不共享任意职责名登记。接收目标改变不授予权限，执行仍使用认证身份，由权限系统按执行者自身的权限判定（decision_b820faf42218）。配置缺失或目标删除时返回明确错误，不回退到 Leader。

## 指令一览

| 指令 | 改变状态 | 作用 | 默认方案要求 |
| --- | --- | --- | --- |
| `CreateProject` | 是 | 创建一个 Project 及其目录 | 免检 |
| `ListProjects` | 否 | 列出能看到的 Project，带团队规模与最近变化 | 对“公共内容”有 @read |
| `GetProject` | 否 | 读取 Project 信息、摘要、团队、资源数量与最近修改的资源 | 对 `project_id` 有 @read |
| `GetScopeMembers` | 否 | 读取可见直接成员或预览选区的操作目标 | 页面身份，入口免检；按范围逐层核对读取权限 |
| `ApplyScopePermissions` | 是 | 重新展开选区，核对预览并逐项操作持久权限表项 | 页面身份，入口免检；范围按读权限，表项逐项按原指令鉴权 |
| `UpdateProject` | 是 | 修改 Project 的状态、截止日期、类型、说明、标签、摘要或头像 | 对 `project_id` 有 @write |
| `DeleteProject` | 是 | 删除一个 Project 及其全部内容 | 对 `project_id` 有 @write |
| `GetProjectDeletion` | 否 | 原删除者查询已注销项目的后续效果 | 入口免检；owner 仅允许原删除者且名称尚未重新登记 |
| `RenameProject` | 是 | 修改 Project 的 ID 并移动项目目录，Portal 中的引用一起改 | 对 `project_id` 有 @write |
| `MoveLineageObjects` | 是 | 把一组对象及其中的 Resident 原子迁移到目标 Lineage，保留身份、会话和运行游标。 可选 expected_version 使用 GetLineage.result.lineage.revision；仅在本次调用对各 Lineage 的首次定义提交短事务内比较，后续提交不重复比较；外部工作不在该事务内。不一致返回 instruction.conflict，error.details.current_version 为当前 revision。跨 Lineage 可传以 Lineage ID 为键的版本映射；未传时按提交时合并处理。RunWorkspaceHandoff 不使用 Lineage revision 前提；未写定义时不比较。 | 对 `lineage_id` 有 @manage；对 `target_lineage_id` 有 @manage |
| `GetMoveOperation` | 否 | 读取迁移操作的进度 | 对“公共内容”有 @read |

## Project

Project 的资源操作由 ResourceService 执行（decision_898b8911a2ff 的“指令在哪里执行”）。

### `CreateProject`

**创建一个 Project，建立项目目录、种子文件及其 Project 层 Lineage 和 Leader，并让创建者成为该 Project 的 admin。**

- 参数：`project_id`（填写项目实际名称，由 1 到 80 个字母（包括中文）、数字或 `_ . @ + -` 组成，须避开统一资源 ID 格式，包括尚未登记的类型前缀）、`project_type`、`description`（可选）、`status`（可选）、`ddl`（可选）、`tags`（可选）、`language`（可选，`zh-CN` 或 `en`，默认 `zh-CN`；只选择新项目种子文档的语言，不保存为项目元数据或修改已有正文）。
- 结果：新 Project 的信息。
- 项目 ID、已登记路径或目标目录冲突时拒绝创建，不覆盖已有内容。项目目录固定为 projects 区域的 `<项目 ID>/`。
- 创建后短暂等待资源索引收录新项目，随后内部幂等创建 Project 层 Lineage 和 Leader；通过 RegisterResource 注册 Project 也执行同一流程。
- 项目登记完成而主体初始化失败时，返回可重试的恢复回执。使用原幂等键重试只补齐主体，不重复创建项目目录。前端读取导航里的既有主体，不在打开项目时创建。

### `ListProjects`

**列出调用者能看到的全部 Project：登记信息，以及团队规模、正在运行的 Resident 数和最近一次变化的时间。**

- 参数：无。
- 结果：`projects` 按项目登记的顺序排列，每项包括：
  - 登记字段：`project_id`、`status`、`project_type`、`description`、`ddl`、`tags`；
  - 团队：`project_resident_id`（Project 层 Lineage 的 Leader）、`lineage_count`（普通 Lineage 数）、`resident_count`、`running_resident_count`；
  - `last_changed_at`：项目下资源最近一次修改的时间，项目还没有资源时为空。
  另有 `status_vocab`：项目可用的状态。
- 列表只含调用者能读的 Project。团队数字只统计调用者能读的 Lineage：Project 层 Lineage 和普通 Lineage 计入，个人和 User 层 Lineage 不计入。Project 层 Lineage 的画布中引用的子 Lineage Leader 只算作其所在 Lineage 的成员。
- 项目页的列表（decision_46c37026e8ea）、Society 与 HATG 的项目选择都读这条指令。

### `GetProject`

**读取 Project 的登记信息、`summary.md`、团队、各类资源的数量和最近修改的资源。**

- `project_id` 指定项目。默认返回下列全部字段。可选的 `include_resources=false` 省略统计，`resource_counts` 和 `recent_changes` 分别为空对象和空数组。
- 按需读取可传 `view`，与 `include_resources` 互斥。`team` 只返回 `project` 和 `team`，前者只含 `resource_id`、`status`、`project_type`、`description`、`ddl`、`tags` 和 `avatar`。`resources` 只返回 `resource_counts` 和 `recent_changes`。两种读取都校验项目权限，均跳过摘要文件。
- 结果：
  - `project`：项目的资源记录，另带 `status`、`project_type`、`description`、`ddl` 与 `tags`；
  - `summary`：`summary.md` 的内容，不存在时标明；
  - `team`：`project_resident_id`、`project_lineage_id`、`resident_count`、`running_resident_count`，以及 `lineages`。`lineages` 列出每个普通 Lineage 的 `lineage_id`、`title`、`leader_resident_id`、`member_count` 与 `running_count`，计入规则与 `ListProjects` 相同；
  - `resource_counts`：资源类型到数量的映射；
  - `recent_changes`：最近修改的资源，新的在前，最多 20 项，每项为 `resource_id`、`resource_type`、`title`、`url`、`modified_at`；
  - `status_vocab`：项目可用的状态，与 `ListProjects` 相同。
- `resource_counts` 与 `recent_changes` 不含 Lineage、Resident、Workspace 和 Family，团队另由 `team` 给出。两者都只含调用者能读的资源。
- 团队由 SocietyService 的 Project 领域给出；Resident 的实时状态和工作摘要由调用者另外读取（`ListResidentStates`、`GetResidentSummaries`）。

### 成员菜单和批量权限

页面调用 `GetScopeMembers` 读取当前身份可见的直接成员。Project 返回可读的非个人 Lineage，Lineage 返回活动节点中已登记就绪、可读的 Resident。服务端先检查范围的读取权，再批量读取成员。菜单按返回的成员类型显示标签、头像和导航。

传入 `selected_ids` 时，服务端复核选项仍是可见直接成员。空数组只产生空预览。`resource` 方向以所选成员为资源，`holder` 方向以所选 Resident 或所选 Lineage 内的可见 Resident 为主体。多个 Lineage 共同引用的 Resident 只计一次。预览返回按 ID 排序的完整目标集合 `target_ids`。

用户确认后，`ApplyScopePermissions` 按当前身份重新展开同一选区。选项失效、目标为空或与预览不一致时，整批不写入。批量开始后的成员变化不扩展本批目标。

复核通过后，固定另一端 `target` 和 A 节点 `a`。`grant` 逐项创建持久许可。`delete` 按 `ListPermissionEntries` 的权限逐项核对调用者，分批查询获准的 P、A、R 组合。只取完全匹配的持久表项，包含停用项与两种效果。读取被拒或失败计入该项失败，获准且没有匹配项视为成功。

每个目标沿用自己的幂等键，以原身份独立鉴权和提交。同一目标的匹配项带读取时的版本一同交给 `DeletePermissionEntry`。删除时重新核对表项所在资源的写权限，任一版本变化则该目标全部保留。不同目标分开提交，使单项拒权或冲突不影响其余目标。结果包含成功数与逐项失败原因。

### `UpdateProject`

**修改 Project 的状态、截止日期、类型、说明、标签、摘要或头像。**

- 参数：`project_id`、`changes`（可以包含 `status`、`ddl`、`project_type`、`description`、`tags`、`summary` 与 `avatar`）。
- 结果：修改后的项目信息；修改了头像时带上保存后的 `avatar`。
- `description` 去掉首尾空白后保存；`tags` 是字符串数组，去掉空白、空项和重复项后整体替换原标签。
- `summary` 以完整文本替换 `summary.md`；不存在时创建。
- `avatar` 为 `{"sprite_index": 0–41}`、`{"upload_id": …}`（`CreateUpload` 用途 `avatar` 的已完成上传）或 `null`（回到名称首字），见 decision_5bc3fdfc7eec。DeleteProject 同时删除头像，RenameProject 把头像移到新 ID 下。

### `DeleteProject`

**删除一个 Project 及其下的全部内容：项目的资源、Lineage 与 Resident，以及项目目录下的全部文件。**

- 参数：`project_id`。
- 结果：被删除的项目 ID，随之删除的资源、Lineage 与 Resident 的 ID，以及 `unlinked`：其他功能共享库中只去掉了与该 Project 关联、本身保留的对象，按功能键分组（例如 `paper` 是论文 ID）。
- 删除可以处理有内容的项目。项目中的 Resident 完成或停止排队任务、运行任务和 Fork 创建任务，相关迁移结束后，可以删除其 Lineage。先注销项目下的资源登记，再删除全部 Lineage（包括 Project 层 Lineage）及其中的 Resident，最后删除项目目录下的全部文件和目录。Lineage 与 Resident 目录同样直接删除，不保留任何归档；项目登记同时移除，并写入审计记录。完整顺序见 decision_4648f7fa3295。
- 删除后不能恢复。谁可以执行由权限系统决定：默认模板要求对该 Project 有 admin，即创建者、管理员或经实例中增加的表项、临时凭证取得 admin 的主体。
- 中途失败时返回错误，已经删除的内容不恢复；再次调用会继续删除剩余部分。资源注销失败时返回 `instruction.failed`，`details.failed` 列出失败的资源，项目文件保持不动。

### `GetProjectDeletion`

**原删除者只读核对 Project 已注销后的效果，不重新执行删除。**

- 参数：`project_id`。
- 结果：`project_id`、`registration_status=unregistered`、`deleted_at` 与原回执的 `effects`（status、completed、errors、attempts）。`pending` 保持未完成，不能替代 `complete`。目录清理另外查询 `GetDirectoryCleanup`。
- ResourceService 依据持久删除回执中的 `deleted_by` 核对真实认证调用者。只有原删除者且该名称当前未重新登记时返回；其他主体、缺失回执和同名新项目均返回 `instruction.not_found`。不要求已移除对象上的权限，不泄露其他删除者的审计，也不授予删除现有项目的权限。
- 查询不运行效果、不重试业务、不重建权限或目录。调用方不能把 DeleteProject/ResolveResource 的权限拒绝、权限隐藏的不存在或过滤列表当作完成。

### `RenameProject`

**修改 Project 的 ID，并把项目目录移到 projects 区域的 `<新 ID>/`；Portal 中对旧 ID 和旧目录的引用一起改。**

- 参数：`project_id`、`new_project_id`（规则与 `CreateProject` 的项目 ID 相同）、`dry_run`（可选；只检查并报告将要修改的内容，不做修改）。
- 结果：新旧项目 ID 与目录、暂停接单的 Resident、各表改写的行数（含权限树路径）、改写的文件与链接、执行环境状态，其他功能共享库中改用新 ID 的对象（`relations`，按功能键分组，例如 `paper` 是论文 ID；`dry_run` 时是将要改的对象），以及提到旧目录的服务脚本（`external_references`，Portal 不修改，需人工检查）。`dry_run` 另外返回正在执行的 Resident 与阻止改名的挂载和服务。
- 默认模板要求对该 Project 有 admin。新 ID 已被其他 Project 使用、目标目录已存在、旧 ID 同时是 Project 状态或知识标签时拒绝。只改 ID 而目录已经是 `<新 ID>/` 时不移动目录。
- 执行顺序：项目 Lineage 中的 Resident 和工作区在项目目录中的 Resident 先暂停接单；其中有 Resident 正在执行时拒绝，接单恢复原状。然后移动目录，按 decision_4648f7fa3295 中各属主声明的范围更新项目身份、当前项目关联、登记路径和权限树中的 Project 节点（decision_b820faf42218）。同名的用户名、正文、历史记录及无项目语义的字段保留原值。事务失败时目录移回原处。最后改写目录内提到旧路径的文本文件、`summary.md` 与 `agent_port/boot.md` 标题中的项目 ID、`#project("<ID>")` 标记，更新 git worktree 的双向链接、Lineage 目录入口等指向旧目录的符号链接，以及按工作目录保存的执行环境状态（Codex 信任目录、Claude Code 项目文件夹、Kimi 会话目录），然后恢复接单。
- 历史记录保留原文：对话事件、聊天消息、执行记录、审计与指令记录不改写。旧路径前后紧接其他路径字符时视为别的路径，不改写。
- Portal 之外的挂载点位于项目目录中，或 systemd 服务配置使用该目录时拒绝改名：这些需要先由管理员迁移。
- 移动后修改文件出错时不回滚，错误列在结果的 `files.errors` 中。

## 知识标签配置资源

全站共用的知识标签（每项为 `id`、`folder`、`description` 与可选的 `param`）保存在 `knowledge_tags` 类型的共享单例 `knowledge_tags_7d4e9a2c6f10`。`ReadResource` 以该 ID 为 `address`，返回 JSON 数组正文 `text` 和内容版本 `version`。`UpdateResource` 以同一 ID 为 `resource_id`，在 `changes.content` 传入整张标签列表的 JSON 字符串，并在调用信封用读取到的版本作为 `expected_version`。版本冲突返回 `instruction.version_conflict`，调用者应重新读取后合并修改。

- 标签 ID 以小写字母开头，只含小写字母、数字和下划线；`folder` 是 `knowledge_base` 下的一层目录名，缺省与 `id` 相同。ID 或 `folder` 重复、缺少 `description` 时拒绝修改。
- 修改只改配置：新建的 Project 读取该资源，按其中的 `folder` 建立 `knowledge_base` 子目录；已有项目的目录迁移、历史条目的处理与模板说明由调用者完成（Skill `add-resource-type` 的 `knowledge-folders.md`；改名与删除映射见 Skill `rename-resource-type`、`disable-resource-type`）。
- 用真实调用身份核验该单例的共享权限。`ReadResource` 要求对“共享”有 `@viewer`，`UpdateResource` 要求对“共享”有 `@admin`。

## 跨 Lineage 迁移

### `MoveLineageObjects`

**把一组对象及其中的 Resident 原子迁移到目标 Lineage，保留身份、会话和运行游标。**

- 参数：`lineage_id`、`object_ids`、可选的 `target_lineage_id`（省略时迁入一个新 Lineage）与 `allow_empty_source`（默认 `false`）。迁移单个 Resident 时，`object_ids` 只传该 Resident 的 ID。
- 结果：迁移操作 ID、源与目标 Lineage ID 和被断开的关系。
- 省略目标时，新 Lineage 的标题为“<源标题> · 迁出”，Project 和 `lineage_membership` 与源相同。个人 Lineage 可以保持空的 Project。
- 迁移不要求调用者先整理选区，也不要求选中的对象先停下来。选区与外部之间的连线、继承关系和算子执行者绑定自动断开，结果中列出被断开的关系；正在进行的工作照常继续，Resident 的等待队列随它一起迁移，跨边界连线上等待投递的调用随连线删除。
- 迁入子图保持可见对象的内部相对位置；整体平移到与目标图已有对象不重叠的位置。Function Block 内部隐藏对象保留其内部布局，目标图原有位置不变。
- 选区包含源 Lineage 的 Leader 时，源 Lineage 从仍归属它的 Resident 中随机选出新的 Leader，候选排除算子执行者和其他 Lineage 的结构引用。Project 层 Lineage 必须保留自己的 Leader。完整规则见 decision_6fc653d55c79。

### `GetMoveOperation`

**读取一次迁移操作的阶段和终态。**

- 参数：`operation_id`。
- 结果：迁移阶段、终态和错误。
- 只凭操作 ID 读取，调用者需要能读取迁移涉及的两个 Lineage。

## 应用配置与执行身份

DeliverMessage 使用明确的 resident_id。Family 路由读取 Family 的结构化成员关系。

应用配置保存各应用把工作交给谁：`resident_discovery`、`resident_summary`、`semantic_search:<surface>`、`resource_chat:<resource_type>` 和 `tau`。应用按明确类型读取自己的配置，不按职责名解析。

所有应用的配置都保存在 lineage schema 的核心表 `application_targets` 中，每个应用一行，以应用名为键。每行在 `resident_id` 或 `lineage_id` 中填一个，指向该应用的目标 Resident 或 Lineage；另外记录修订号、是否暂停接收、原因、修改者和修改时间。表本身不限定应用名，也不限定检索范围或资源类型，允许哪些应用由代码声明：

- 核心应用由 `application_targets.py` 声明，包括 `resident_discovery`、`resident_summary`、`semantic_search:<surface>` 和 `resource_chat:<resource_type>`。资源聊天覆盖知识条目、Skill、仓库、文章、实验和设备；Project 没有资源聊天，项目对话是 Project Resident（decision_46c37026e8ea）。
- 功能应用由功能通过 `application.targets` 接入点声明（decision_15aab18c0ab3）：Test 声明 `tau`，目标是 Lineage，并支持暂停接收。

声明里写明目标类型，读取时也按这个类型取值，Lineage 应用不能当作 Resident 读取。打包时去掉某个功能后，它的应用名不再被接受，但它在表里的行保留，只是没人再读；去掉功能不需要改 schema。

更换承担者是很少发生的维护操作，没有对应的 ISA 指令。维护者在主机上运行 `scripts/application_target.py`：

- `show <application>` 打印当前配置：`target_id`（Resident 或 Lineage，按应用类型固定）、`target_available`（目标当前存在且未删除）、`revision`、`admission_state`（`open`、`paused` 或 `unconfigured`）、`reason`、`updated_by`、`updated_at`。
- `set <application> --expected-revision N --actor <名字>` 加上 `--target`、`--pause`/`--resume`、`--reason` 中的一项或多项修改配置。`--expected-revision` 必须等于 `show` 读到的 revision，不一致时拒绝，避免两位维护者互相覆盖；`--actor` 记为 `updated_by`。目标必须存在且未删除，类型与应用要求一致。
- 暂停接收（`--pause`）表示应用暂停接收新工作：应用在登记新工作前检查它并明确拒绝，已经接收的工作照常完成和恢复。只有声明了支持暂停的应用实现这一检查，目前只有 `tau`：暂停后新的 TAU Campaign 在登记前拒绝（decision_c953eab654cd）。其他应用只能读取和按版本切换目标，要求暂停时明确报错。
- 支持暂停的应用切换目标前必须已经暂停接收，恢复接收另行提交；暂停、恢复和切换在同一条配置记录上串行提交，切换不会与正在登记的新工作交错。

Which Resident 推荐的功能开关由当前目标 Resident 所属 Lineage 中的 Event 和 Effect 负责。该应用不支持暂停接收：应用配置只选择承担者，SetComponentPaused（`paused: true|false`）控制图中组件，不在应用配置复制关闭状态。应用按 `system:<application>:event|effect` 的 client_key 定位组件，核验 Event → Effect → 当前承担者的完整连接，再触发真实 Event。修改承担者后，连接不一致的请求拒绝派发，管理者须显式修复目标连线。推荐保持网页请求者，后续 Effect 使用该发起身份检查权限。

由人或 Resident 触发的 Event 保留原请求者作为 initiated_by；没有发起者的自动 Event（定时、文件、发布等）以 Lineage 登记的运行身份 `run_as_principal` 执行（decision_4adcc1ff2f2c）。Effect 按这个身份检查权限。Family 消息可以由明确的门面路由发出，这不改变执行身份。系统不借用 Leader、owner 或其他 Resident 的身份。

## 参数名契约

下表列出 arguments 内的顶层参数名；必填条件、类型和枚举以 GetInstructionSchema 为准。调用信封中的 expected_version、idempotency_key 与 wait_seconds 不列入 arguments。

| 指令名 | arguments 参数名 |
| --- | --- |
| `CreateProject` | `project_id`、`project_type`、`description`、`status`、`ddl`、`tags`、`project_users`、`language` |
| `ListProjects` | 无 |
| `GetProject` | `project_id`、`include_resources`、`view` |
| `GetScopeMembers` | `scope_id`、`selected_ids`、`mode` |
| `ApplyScopePermissions` | `scope_id`、`selected_ids`、`mode`、`target_ids`、`target`、`a`、`action` |
| `UpdateProject` | `project_id`、`changes` |
| `DeleteProject` | `project_id` |
| `GetProjectDeletion` | `project_id` |
| `RenameProject` | `project_id`、`new_project_id`、`dry_run` |
| `MoveLineageObjects` | `lineage_id`、`object_ids`、`target_lineage_id`、`allow_empty_source` |
| `GetMoveOperation` | `operation_id` |

## Project 改名的区域登记一致性

RenameProject 搬迁项目目录时，同步更新当前登记中的 `projects:<旧项目>/…` 区域引用和绝对路径。目录或文件已经不存在的登记也按前缀搬迁，不能按文件存在性跳过。Project、Workspace、Repo 与 Resident 的 ID 和绑定关系保持不变；数据库 JSON、登记文档及当前引用使用同一重写规则。历史消息、执行记录与删除时的历史事实保留原文。名称只是以旧项目名开头的其他项目不变。

改名后的验收包括：全部存活 Resident 的默认 Workspace 可解析且存在，项目及附属登记均指向新路径；随后 DeleteProject 按新目录删除，不能因登记仍在旧路径而留下孤儿目录。
