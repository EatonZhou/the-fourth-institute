---
kb_id: decision_ad3e21094f14
type: decision
project: AI员工
created_at: '2026-09-28'
version:
  number: 83
  created_at: "2026-09-28T10:45:00Z"
  created_by:
    user: "weihao"
    agent: "resident_2a1fc6cd272d"
  updated_at: "2026-12-04T15:50:29Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_isa_g7_audit.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/management_common/test_isa_uploads.py
  related:
  - decision_355ed742bca5
  - decision_4648f7fa3295
  - decision_61e50306cc79
  - decision_898b8911a2ff
  - decision_4a9ba5dfada6
  - decision_b6e74d78f7b6
  - decision_8838269736d3
  - decision_4aa13bc21e8e
  - decision_7ef392b5f60d
  - decision_b820faf42218
  - decision_600ae27b0538
  supersedes: []
  derived_from:
  - decision_898b8911a2ff
  - thinking_ca8f397a47de
---
# HATG ISA：资源指令

资源指令让人和 Agent 查找、读取和保存 TFI Portal 中的持久内容。Resident 查资料、读取某份 Design、保存报告，页面打开资源详情，都使用这一类指令。本类指令都由 ResourceService 执行。所有指令共同遵守的调用格式、执行流程和错误语义见 decision_898b8911a2ff。

本篇负责资源 ISA 的指令名、参数和返回信封；ResourceService 方法与提交语义以 decision_b6e74d78f7b6 为准，资源类型声明以 decision_355ed742bca5 为准。权限要求见下表及正式 GetInstructionSchema；查找和读取仍有 viewer 要求，不能理解为免检。权限引擎与默认方案分别以 decision_b820faf42218、decision_600ae27b0538 为准；领域的私有性、存在性和字段约束继续生效，授权不扩大资源能力。

## 操作的对象

- **资源**：在 ResourceService 中登记、拥有统一 ID 的对象，例如 `decision_*`、`paper_*`、`repo_*`、`workspace_*`、`device_*`。GPU、磁盘等设备也是资源，它们的登记和修改使用本类指令，运行状态由运行环境指令（decision_4527448ad07f）读取。一条资源记录包含类型、标题、所属项目、正文或文件位置，以及该类型支持的操作。统一 ID 与地址规则见 decision_4a9ba5dfada6，ResourceService 的行为见 decision_b6e74d78f7b6。
- **资源地址**：统一 ID，或统一 ID 加内部路径。例如 `workspace_1a2b3c4d5e6f/file/report.md` 指向某个工作区中的 `report.md`。读取类指令都接受地址。
- **工作区文件**：Workspace、Resident Folder 或 Lineage Folder 中的文件和目录。三者都用根对象的 ID 加 `/file/<相对路径>` 引用。工作区与 Resident 的关系见 decision_8838269736d3。

## 指令一览

| 指令 | 改变状态 | 作用 | 默认方案要求 |
| --- | --- | --- | --- |
| `SearchResources` | 否 | 按关键词、类型、项目和状态查找调用者可以看到的资源。 | 对“共享”有 @viewer |
| `ResolveResource` | 否 | 把地址解析为资源记录 | 对 `address` 有 @viewer |
| `SetBackendUseScope` | 是 | 替换 AI 接入的使用范围，保留登记人的管理权。 | 对 `resource_id` 有 @admin |
| `GetBusinessTask` | 否 | 按种类和任务 ID 读取任务。 | 免检；核验发起者或对象读取权 |
| `ListBusinessTasks` | 否 | 分页读取对象或发起者的任务。 | 免检；逐项核验可见性 |
| `ReadResource` | 否 | 读取资源正文或资源内部文件 | 对 `address` 有 @viewer |
| `ListResourceFiles` | 否 | 分页列出目录的直接子项 | 对 `address` 有 @viewer |
| `ListResourceTypes` | 否 | 列出全部资源类型声明、状态、实例数和提供者能力。 | 对“共享”有 @viewer |
| `GetResourceType` | 否 | 读取一个资源类型是否可以登记、修改和撤销登记。 | 对“共享”有 @viewer |
| `SetResourceTypeEnabled` | 是 | 启用或停用一个资源类型，可选信封版本前提 | 对“共享”有 @admin |
| `RegisterResource` | 是 | 登记一个新资源 | 对新对象的所属位置有 @contributor |
| `CreateWorkspace` | 是 | 在空位置创建 Workspace | 固定槽要求对“共享”有 @admin；给出 `owner_id` 时对该所属对象有 @contributor |
| `RegisterWorkspace` | 是 | 将现成目录接入为新的 Workspace | 固定槽要求对“共享”有 @admin；给出 `owner_id` 时对该所属对象有 @contributor |
| `GetDirectoryCleanup` | 否 | 读取对象的目录文件清理进度 | 固定槽免检；领域只向原操作调用者或有对象读取权限的调用者返回清理记录 |
| `UpdateResource` | 是 | 修改资源的正文或元数据 | 对 `resource_id` 有 @contributor |
| `UnregisterResource` | 是 | 撤销资源登记 | 对 `resource_id` 有 @admin |
| `CreateKnowledgeFile` | 是 | 在知识条目的附件目录内新增文本文件 | 对 `resource_id` 有 @contributor |
| `UpdateKnowledgeFileName` | 是 | 重命名知识条目的 Markdown 主文件 | 对 `resource_id` 有 @contributor |
| `MoveKnowledgeItems` | 是 | 把一批知识条目和 Skill 迁入目标 Project | 对 `project_id` 有 @contributor；源条目另核 |
| `UpdateDeviceSshCredential` | 是 | 保存设备的 SSH 密码凭据，不回显内容 | 对 `resource_id` 有 @admin |
| `DeleteDeviceSshCredential` | 是 | 删除设备的 SSH 密码凭据 | 对 `resource_id` 有 @admin |
| `CheckDeviceSsh` | 否 | 测试到设备的 SSH 连接 | 对 `resource_id` 有 @viewer |
| `RunDeviceCommand` | 是 | 用设备绑定的 SSH 身份在远端执行一条命令 | 对 `resource_id` 有 @use_device（默认全员拥有） |
| `AuthorizeSshHost` | 否 | Resident shell 中 Portal 的 ssh 包装静默调用：按 ssh 目标找到设备，判断调用者有没有“使用设备”；未登记的目标放行 | 免检（处理器判定） |
| `UpdateWorkbenchPage` | 是 | 保存一次页面生成结果 | 对 `resource_id` 有 @contributor |
| `UpdateWorkbenchReversePlan` | 是 | 保存一份反向整理计划 | 对 `resource_id` 有 @contributor |
| `CreateUpload` | 是 | 开始一次文件上传，返回上传句柄和写入字节的数据通道地址。 | 免检 |
| `UpdateWorkspaceFile` | 是 | 写入工作区中的文本文件 | 对 `address` 有 @contributor |
| `CorrectResourceLifecycleAssociation` | 是 | 原生命周期调用者凭owner核验的持久Project根依赖证据解除错误夹具关联；仅关闭准入后可用，保留审计，不注销或删除Workspace，不完成scope。 | 免检；对 `resource_id` 有 `@viewer` |
| `GetResourceCreation` | 否 | 读取父 Lineage 中的资源创建状态与 writer 证据状态。 | 对 `lineage_id` 有 `@viewer` |
| `CancelResourceCreation` | 是 | 持久撤销未登记的资源创建并阻止继续或重试；文件清理须证明 writer 已停止，证据不足保持 pending。 | 对 `lineage_id` 有 `@contributor` |
| `CreateUploadFromFile` | 是 | 按调用者当前权限读取已有资源文件，复制为已完成的上传；不创建字节上传通道。 | 免检 |
| `ApplyArchiveDrafts` | 是 | 正式应用所选归档草稿并更新索引。 | 免检；核验同源网页登录与领域权限 |
| `ApplyArticleCommentAction` | 是 | 创建/回复/解决/重开/编辑/删除评论。作者取认证主体；edit/delete/resolve/reopen 必须传线程 version，冲突409；锚点为UTF-16偏移。相同请求重试沿同一 idempotency_key。 | 对 `article_id` 有 @contributor |
| `CancelExplanationMedia` | 是 | 原请求者取消指定档位的视频任务。 | 对 `address` 有 @contributor |
| `CancelExplanationReview` | 是 | 原请求者取消审核并关闭本轮交接。 | 免检 |
| `CompileArticle` | 是 | 编译 Article；需协作权限。失败返回422及有限日志，同键重试不重新编译。新尝试使用新键。 | 对 `article_id` 有 @contributor |
| `CreateKnowledgeArchive` | 是 | 提交原始材料建立归档任务。 | 免检；核验同源网页登录与领域权限 |
| `CreatePaperArchive` | 是 | 创建指定空间的自建仓库。 | 免检 |
| `CreatePaperArchiveFolder` | 是 | 在指定空间的仓库建目录。 | 免检 |
| `DeleteCatalogSemanticSearch` | 是 | 取消并删除一个目录语义检索。 | 免检；核验页面主体与领域权限 |
| `DeleteKnowledgeArchive` | 是 | 删除当前用户的指定归档任务。 | 免检；核验同源网页登录与领域权限 |
| `DeleteKnowledgeDetail` | 是 | 移除知识条目及其所属文件。 | 免检；核验同源网页登录与领域权限 |
| `GenerateArchiveDrafts` | 是 | 生成所选条目的归档草稿。 | 免检；核验同源网页登录与领域权限 |
| `GetArticleBuild` | 否 | 读取构建报告和可用PDF URL；下载保留认证HTTP。 | 对 `article_id` 有 @viewer |
| `GetArticleBuildPreflight` | 否 | 读取已登记 Article 的构建和依赖预检，不安装依赖。 | 对 `article_id` 有 @viewer |
| `GetArticleBuildSettings` | 否 | 读取 Article 当前构建设置及工具链信息。 | 对 `article_id` 有 @viewer |
| `GetCatalogRecord` | 否 | 读取目录记录及其展示属性。 | 免检；核验页面主体与领域权限 |
| `GetExplanationMedia` | 否 | 读取固定解释包指定档位的视频状态。 | 对 `address` 有 @viewer |
| `GetExplanationPageReview` | 否 | 读取当前调用者可见的解释页审核状态。 | 对 `address` 有 @viewer |
| `GetKnowledgeArchive` | 否 | 读取一个归档任务的状态。 | 免检；核验同源网页登录与领域权限 |
| `GetKnowledgeChat` | 否 | 读取知识条目绑定的聊天。 | 免检；核验同源网页登录与领域权限 |
| `GetKnowledgeDetail` | 否 | 读取知识文件详情。 | 免检；核验同源网页登录与领域权限 |
| `GetKnowledgeGraph` | 否 | 读取整个可见知识图或条目邻接图。 | 免检；核验同源网页登录与领域权限 |
| `GetKnowledgeIndex` | 否 | 读取可见知识的索引页。 | 免检；核验同源网页登录与领域权限 |
| `GetKnowledgeItem` | 否 | 按 ID 读取知识条目。 | 免检；核验同源网页登录与领域权限 |
| `GetPaperArchiveTree` | 否 | 读取指定空间的目录及论文指针。 | 免检 |
| `GetProjectDiscussions` | 否 | 读取当前调用者已有且仍可见的项目资源讨论。 | 对 `project_id` 有 @viewer |
| `GetResourceBackupOverview` | 否 | 读取当前登录用户可见的历史备份状态、运行记录与恢复指南。 | 免检 |
| `GetResourceIndexStatus` | 否 | 读取当前资源索引状态。 | 免检；核验页面主体与领域权限 |
| `GetResourceReference` | 否 | 读取资源引用及其可导航入口，包括 Resident 门面。批量读取逐项检查当前主体权限，返回同序 items；无法读取的位置为 null。 | 免检；核验页面主体与领域权限 |
| `InstallArticleDependencies` | 是 | 安装由Article现有预检确定的缺失依赖；需协作权限，不接受包名或命令，同键重试不重复执行。 | 对 `article_id` 有 @contributor |
| `ListArticleComments` | 否 | 读取 Article 评论及认证 actor、当前 can_write。 | 对 `article_id` 有 @viewer |
| `ListArticleFiles` | 否 | 分页列出 Article 递归文件树及构建/登记主文件；每页核验当前权限与根绑定。 | 对 `article_id` 有 @viewer |
| `ListArticles` | 否 | 列出调用者可读的 Article 登记及已编译 PDF 元数据；PDF URL 保持 HTTP 下载权限。 | 对“共享”有 @viewer |
| `ListCatalogSemanticSearches` | 否 | 列出当前调用者可见的目录语义检索。 | 免检；核验页面主体与领域权限 |
| `ListKnowledgeArchives` | 否 | 列出当前用户的知识归档任务。 | 免检；核验同源网页登录与领域权限 |
| `ListPaperArchives` | 否 | 列出所选空间的档案及指定论文的收藏状态。 | 免检 |
| `PlacePaperInArchive` | 是 | 在指定空间的仓库添加或移动论文指针。 | 免检 |
| `PrepareKnowledgeChat` | 是 | 准备条目聊天的发送或设置操作。 | 免检；核验同源网页登录与领域权限 |
| `QueryResourceCatalog` | 否 | 读取带属性和分面的资源目录页。 | 免检；核验页面主体与领域权限 |
| `ReadLinkedWorkspaceFile` | 否 | 按现有路径授权读取预览及知识元数据。 | 免检；核验页面主体与领域权限 |
| `RefreshCatalogSemanticSearch` | 是 | 刷新已有目录语义检索。 | 免检；核验页面主体与领域权限 |
| `RefreshResourceIndex` | 是 | 请求刷新资源索引并按需等待。 | 免检；核验页面主体与领域权限 |
| `RegisterPaper` | 是 | 以调用者身份登记论文元数据，已有文献沿用其统一 ID。重试复用 idempotency_key。 | 免检 |
| `ResumeExplanationReview` | 是 | 原请求者续接受阻的审核轮次。 | 免检 |
| `SaveArchiveDraft` | 是 | 保存指定归档草稿。 | 免检；核验同源网页登录与领域权限 |
| `SaveKnowledgeDetail` | 是 | 保存知识文件并通知目录。`text`（完整文件）和 `body`（仅正文）须恰好提供一个，均允许空字符串。 | 免检；核验同源网页登录与领域权限 |
| `SearchArticleFiles` | 否 | 搜索 Article 可编辑源码，沿完整递归树，最多 200 条；空查询返回空结果。 | 对 `article_id` 有 @viewer |
| `SendKnowledgeArchiveMessage` | 是 | 向归档任务发送消息。 | 免检；核验同源网页登录与领域权限 |
| `SetPaperFavorite` | 是 | 更新指定档案的论文指针；默认收藏仅本人可操作。 | 免检 |
| `SetResidentPaperArchiveCollaboration` | 是 | 设置全站 Resident 对用户自建 Paper 档案的协作；默认收藏及近期阅读独立。 | 对“Portal”有 @admin |
| `StartCatalogSemanticSearch` | 是 | 在所选资源目录启动语义检索。Paper 目录支持按 `project_id` 筛选。 | 免检；核验页面主体与领域权限 |
| `StartExplanationMedia` | 是 | 生成视频或向已绑定作者请求分镜。 | 对 `address` 有 @contributor |
| `StopArticleBuild` | 是 | 停止该 Article 的在途编译；需协作权限，保留原进程树停止行为。 | 对 `article_id` 有 @contributor |
| `SubmitExplanationMediaReview` | 是 | 提交或重试已生成视频的独立审核。 | 对 `address` 有 @contributor |
| `SubmitExplanationPageReview` | 是 | 提交固定 high 解释页的独立审核。 | 对 `address` 有 @contributor |
| `SuggestCatalogResources` | 否 | 在调用者可见的资源中补全输入。 | 免检；核验页面主体与领域权限 |
| `UpdateArchiveCandidates` | 是 | 更新归档候选条目。 | 免检；核验同源网页登录与领域权限 |
| `UpdateArticleBuildSettings` | 是 | 修改构建设置并通知资源索引；需协作权限。只填写需要改变的字段。 | 对 `article_id` 有 @contributor |

## 业务任务历史

`GetBusinessTask(kind, task_id)` 返回一次任务的当前状态、进度、时间与结果引用。`ListBusinessTasks` 至少指定对象 `subject` 或发起者 `actor`，可用 `unfinished` 筛选未结束任务，并以返回的 `next_cursor` 继续。两条指令允许发起者读取自己的任务，也允许当前对对象有读取权限的人读取对象的任务。对象删除后发起者仍可读取自己的历史。任务的原始输入只供所属服务处理。

## 查找与读取

### 对象文件引用

`ResolveResource` 和 `ReadResource` 的必填参数 `address` 接受合法的字符串资源地址，也接受对象文件引用。结构化形式必须恰好包含 `workspace_id`、`repo_id`、`article_id` 中的一个，以及字符串 `relative_path`；ID 的类型必须与字段匹配，不能附加其他字段。例如：

```json
{"address": {"workspace_id": "workspace_0123456789ab", "relative_path": "reports/result.md"}}
```

`relative_path` 用 `/` 分隔，空字符串指向对象目录根；拒绝绝对路径、盘符、`.`、`..`、空路径段及软链接越界。服务先确认对象存在并检查调用者权限，再按对象当前登记的位置读取文件；对象移动不改变引用，不回退到旧的绝对路径。对象文件引用及其对应的 `<资源ID>/file/<相对路径>` 字符串形式分别报告三种失败：对象不存在或已删除、无权访问、文件不存在，遵循目录协议 decision_4aa13bc21e8e。其他资源地址隐藏不可见资源的既有规则不替代这项契约。

合法的 `<资源ID>/file/<相对路径>` 字符串地址继续可用，其他类型原有字符串寻址能力保留。Workspace、Repo 和 Article 文件的读取结果可带 `file_reference`，供报告和交付物保存稳定引用；根对象 ID 字符串仍表示资源本身。ResourceService 的 `resolve`、`reference`、`read_content` 与 `read_content_range` 使用相同的 `address` 契约，区间读取经既有读取/下载通道完成，见 decision_b6e74d78f7b6。

### 上传文件引用

`ResolveResource` 和 `ReadResource` 也接受恰好一个 `upload_id` 字段的文件引用，例如 `{"address":{"upload_id":"upload_ba95597e97d28c70bae9994c"}}`。值沿用上传时取得的句柄。`/api/uploads/<句柄>` 和本实例正式 public/internal origin 或部署显式登记的 public_origin_aliases 下的完整 URL 可作为等价地址，仅允许可选的 `download=1` 查询参数。其他站点、片段和额外字段会被拒绝，不触发远程抓取。

上传文件由上传领域检查活跃认证身份、完成状态、清理登记和安全路径；所有已认证 User/Resident 都可读。上传句柄不作为资源树节点，普通资源仍按表中的 viewer 权限检查。`ResolveResource` 返回文件 `target` 和只读操作，根 `resource` 为空；`ReadResource` 支持 `meta_only`、`preview`、有界正文及超限下载，返回 `file_reference`、原文件名、类型、大小与内容地址，二进制预览不加载全部字节。

### `SearchResources`

**按关键词、类型、项目和状态查找调用者可以看到的资源。**

- 参数：`q`（关键词，可选）、`resource_type`（可选）、`project_id`（可选，只返回属于这个 Project 的资源）、`status`（可选）、`limit`（可选）、`cursor`（可选，上一页返回的 `next_cursor`，原样交回）。
- 结果：资源摘要列表，每项包含统一 ID、类型、标题、摘要、所属项目和打开地址；命中总数；还有下一页时另返回 `next_cursor`。`project` 在只属于一个项目时是项目 ID，属于多个项目时是 ID 列表，没有项目时是空列表；资源有状态时同时返回 `status`。
- 项目、知识条目、待办和 Skill 是可按类型检索的资源。项目标签属于 Project 的 `tag_vocab`；Agent 的操作说明按其实际登记的 Skill 或知识条目读取。

### `ResolveResource`

**把一个资源地址解析为资源记录，并说明调用者可以对它执行哪些操作。**

- 参数：`address`。
- 结果：资源记录、地址中的内部目标，以及调用者当前可以执行的操作。
- 除上述对象文件引用及其对应的字符串文件地址外，地址不存在或调用者无权读取时返回 `instruction.not_found`。Runtime 不根据相似标题、路径或 ID 猜测其他资源。

### `ReadResource`

**读取资源正文，或读取资源内部某个文件的内容。**

- 参数：`address`、`max_bytes`（可选，默认 4 MiB）、`meta_only`（可选）、`preview`（可选）。后两个参数只用于文件地址。
- 结果：内容类型、版本令牌 `version`，以及内容本身：不超过 `max_bytes` 时直接返回文本或 base64 编码的字节；根资源有版本号时返回该版本号的字符串，缺少版本号时使用资源修改时间或内容摘要。超过时返回一个有时效的下载地址和内容大小，调用者从下载地址分段读取。下载地址形如 `/api/resources/download/<令牌>`，15 分钟内有效，只有发起读取的调用者可以使用，支持单段 `Range` 请求；结果同时给出 `expires_at` 与内容摘要作为 `version`。
- 读取内部文件时使用 `<资源ID>/file/<相对路径>`，文件的 `version` 是内容摘要。读取知识条目根正文得到的数字版本字符串可以用于 `UpdateResource`；下载结果中的内容摘要用于标识本次内容。
- 文件地址的根可以是 Workspace（`workspace_<id>`）、Resident（`resident_<id>`，指 Resident Folder）或 Lineage（`lineage_<id>`，指 Lineage Folder）。Resident Folder 与 Lineage Folder 的文件要求对该 Resident 或 Lineage 有 viewer，Workspace 文件按 decision_8838269736d3 的规则检查。Resident Folder 与 Lineage Folder 无权读取与文件不存在返回相同结果；Workspace、Repo 和 Article 的对象文件引用及其字符串形式遵循上文分别报告三种失败的规则。路径不能含 `.` 或 `..` 段，不跟随符号链接。Resident Folder 与 Lineage Folder 中点开头的路径和凭证类目录不可读取；Workspace 中这些路径仍可按地址读取，只在目录子项里隐藏。
- 地址指向目录时（`<资源ID>/file` 本身即根目录），结果的内容类型为 `application/vnd.tfi.directory+json`，`entries` 列出至多 200 个直接子项，每项含 name、kind、size、modified_at、mtime_ns、相对路径 `path` 和自己的文件地址 `address`。目录在前，名称按不区分大小写的排序键及原名称排序；点开头与凭证类子项不列出，只计入 `hidden_count`。`truncated` 表示还有未返回的子项，此时附带可直接传给 `ListResourceFiles` 的 `next_cursor`。
- 文件地址的结果还给出 name、kind（directory、markdown、json、jsonl、text、image、pdf 或 binary）、modified_at、mtime_ns 和 `content_url`。`content_url` 是 Portal 页面显示和下载该文件的地址 `/api/resources/content?address=…`，每次请求重新检查权限，支持单段 Range，加 `&download=1` 作为附件下载；图片、PDF、音视频内联显示，其他类型按附件返回；响应都带 `X-Content-Type-Options: nosniff` 与 `Content-Security-Policy: sandbox`。Workspace 文件的结果另带 `allows.UpdateWorkspaceFile`，表示调用者能否把这个文件写回同一地址，页面的保存按钮据此显示。
- `meta_only` 只返回元数据，不读内容。`preview` 返回不超过 `max_bytes` 的 UTF-8 文本：文件更长时返回前段并标记 `truncated`，截断的预览不带 `version`；图片、PDF 与其他二进制文件不返回内容，只标记 `binary`。页面的文件预览使用 2 MiB 的 preview。
- 下载地址只对本次调用者有效，到期后失效；每次读取都重新经过权限检查。

### `ListResourceFiles`

- 必填 `address` 沿用 `ReadResource` 的文件夹地址和对象文件引用形式，目标必须是目录。可选 `cursor` 原样传入上一页的 `next_cursor`；可选 `limit` 为正整数，默认 200，只限定单页数量，不限制全部可见子项总数。
- 返回 `entries` 与 `next_cursor`；子项字段与 `ReadResource` 的目录相同，末页游标为空字符串。排序为目录在前、名称 casefold、原名称三个键；游标基于最后返回的键而非偏移量。隐藏项在分页前排除。
- 每页重新核对当前读取权限、对象存活和目录绑定；保留原 `ReadResource` 的明确拒绝规则，新增指令不扩权。游标绑定对象、相对目录及当前目录身份，不能跨目录、跨对象或更换绑定后沿用；格式错误或不匹配须重新从首枚举。
- 这不是文件系统快照：删除已翻过的条目不导致后页移位，已返回的同名键不重复；新增项若排序在游标之前，需重新枚举才能看到。符号链接及私有文件的边界保持原读取规则。

### `ListResourceTypes`

**列出全部资源类型的声明、安装与启停状态，以及有效能力。**

- 无业务参数。
- 结果：`types` 列表和 `registry` 元数据。每项包含类型元数据、`state`、`installed`、`enabled`、`version`、`instance_count`、原始 `declaration`。注册表元数据包含 ID 语法与 `id_exceptions`。

### `GetResourceType`

**读取一个资源类型的声明、状态，以及是否可以登记、修改、撤销登记。**

- 参数：`resource_type`，与 `RegisterResource`、`SearchResources` 同名。
- 结果：类型元数据、`state`、`installed`、`enabled`、`version`、`instance_count`、独立原始 `declaration`，以及 `registerable`、`updatable`、`unregisterable`。
- 顶层 `registerable` 是声明政策与按需装载的 mutation 提供者登记机制的合取；未安装类型为 false。`declaration` 保留全部原始字段，不受有效能力覆盖。类型声明与状态规则见 decision_355ed742bca5。

### 资源类型的写入契约

`GetResourceType.contracts` 和 `ListResourceTypes.types[].contracts` 返回实际装配提供者的登记与修改字段契约：支持的操作分别放在 `register` 和 `update`，不支持的键省略；未安装类型返回空对象。它与类型声明 `declaration` 分开，`registerable` 等有效能力仍按原类型政策、安装与启停规则判定。可读取契约不代表获得修改资源的权限。

每份契约是 JSON Schema Draft 2020-12 对象，给出字段说明、必填项、类型、取值范围、枚举及互斥或条件分支。`default` 说明领域缺省行为，校验器不注入默认值、不转换输入。`integer` 严格接受整数，拒绝布尔、浮点和数字字符串；领域原先明确兼容数字字符串的版本参数会在自身分支中列出。引用只允许本地 `$ref`，不下载外部 schema。

字段声明与实际校验使用同一份提供者快照。RegisterResource 在预留身份与调用领域写入前检查 `fields`；UpdateResource 合并信封版本前提后，在内容审计及领域修改前检查 `changes`。字段不合要求时返回 `instruction.invalid_arguments`，`details` 带 `resource_type`、`operation` 和 `errors`；每项包含 JSON Pointer `path`、`schema_path`、`keyword`、`expected`、`actual_type` 和说明。错误不会回显输入值或正文。路径、权限、当前版本、跨字段业务语义仍由原领域检查，schema 通过不能跳过这些检查。

例如 Knowledge 的 `importance`、`metaness` 类型与范围直接从当前 Knowledge 类型契约读取；不要套用 Experiment 的规则。Skill 没有通用登记契约，其更新分支也不接受 Knowledge 专用的正文替换和版本恢复字段。

Report 的旧字段只在带 `x-resource-mode: legacy-replay-only` 的分支保留，用于原已提交登记的幂等重试。调用必须携带原操作键、匹配原调用者与原登记请求；不会预留新身份。领域继续核实原 Report 已提交且当前调用者可访问。此分支不能创建旧格式 Report，也不能用 origin_key 代替原操作键。

## 登记与修改

### `SetResourceTypeEnabled`

**启用或停用一个资源类型，保留已有实例。**

- 业务参数仅为 `resource_type` 和 `enabled`；目标是类型键 `resource_type`。结果为 `type`、`enabled`、`state` 和递增后的 `version`。
- 版本前提只放在调用信封 `expected_version` 中。调用者可原样传回 List/Get 返回的非负整数 `version`，也可使用以类型键为键的映射；没有状态记录的版本为 0。省略前提时直接更新当前状态。
- 提供前提时，在保存类型状态的同一事务内比较。版本过期返回 `instruction.version_conflict`，`details` 包含 `object_id`（类型键）、`expected_version`、`current_version`，状态与版本均不修改。页面刷新当前类型后让用户决定是否重试，不自动覆盖。
- 未安装类型不能启用；域原因 `resource_type.not_installed` 经 ISA 归一化为 `instruction.invalid_arguments`，保留在 `details.reason`。

### `RegisterResource`

**按资源类型的要求登记一个新资源，记录认证调用者为创建者。**

- 参数：`resource_type`、`fields`（该类型要求的字段对象）。例如 Markdown 知识条目在 `fields` 中提交 `project_id`、`title` 和 `body`，ResourceService 分配统一 ID、生成文件名和头部。
- 结果：新资源的统一 ID 与资源记录。
- **放在 Project 下的类型必须给出位置，没有隐含的默认 Project**（weihao 2026-10-18）。知识条目与实验写 `fields.project_id`；repo 与 Workbench 写 `fields.project_ids`（Project ID 数组），公共内容写 `["@public"]`，`@public` 不能与 Project 同时给出；文章由所在目录决定，目录必须在已登记的 Project 内；设备没有位置。Workbench 从页面设计流程创建时取所绑定 Lineage 的 Project，Lineage 不属于任何 Project 时为公共内容。自动登记（扫描 Project 目录发现的 repo 等）按路径确定位置，不受这条约束；通过 RegisterResource 登记 repo 或 Workbench 而不给 `project_ids` 时登记失败。
- `fields.project_id` 与 `fields.project_ids` 在指令 schema 中声明，该声明不限制各资源类型原有的其他 fields。新资源的创建者记录为认证调用者。
- **登记权限以拟放置位置判定。** RegisterResource 的正式权限声明把 `resource_type` 与 `fields.project_id` / `fields.project_ids` 交给方案的 `place` 规则，要求 contributor；它与登记后入树使用同一放置契约。各类型的默认位置、公共内容和多 Project 的父节点选择，统一见 decision_600ae27b0538；领域仍校验 Project 是否存在和必填位置，权限通过不代替输入校验。

- 用同一幂等键重试时返回同一个 ID，不会登记两次。
- `RegisterResource` 返回成功前同步持久化单条索引摘要；`UpdateResource` 与 `UnregisterResource` 请求有时限的索引确认。提交后失败与未确认结果见 decision_b6e74d78f7b6，不把领域已提交误判为未执行。资源类型要求目录是 Git 检出而目录不是时，以 `instruction.conflict` 失败，`details.reason` 为 `git_checkout_required`；在 `fields` 中给出 `initialize_git: true` 可让服务先初始化 Git。

### `CreateWorkspace` 与 `RegisterWorkspace`

**CreateWorkspace 在尚未占用的位置创建空 Workspace；RegisterWorkspace 将已经存在的目录登记为一个新的 Workspace 对象。** 两者由 ResourceService 执行，WorkspaceStore 保存身份、位置、来源和目录归属。通用 `RegisterResource` 不开放 Workspace 登记；新对象的接入使用 `RegisterWorkspace`，Resident 的使用关系继续由绑定指令管理。

| 参数 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `path` | string | 是 | 区域内或区域外的绝对目录路径，最长 4096 字符；父目录必须存在 |
| `operation_id` | string | 是 | 本次业务操作的稳定 ID，最长 200 字符；重试沿用同一值 |
| `owner_id` | string | 否 | 目录所属的 Resident、Lineage 或 Project ID；省略时属于新 Workspace 自己 |
| `title` | string | 否 | Workspace 名称，最长 200 字符；未提供时按 Workspace 的默认名称规则处理 |

两条指令的结果都包含 `workspace_id`（稳定的新对象 ID）与 `resource`（Workspace 资源记录）。CreateWorkspace 的来源为 `origin=created`，RegisterWorkspace 为 `origin=adopted`。来源由操作决定，不能由调用者另传 `origin` 改写。`owner_id` 只决定目录随谁删除，不授予权限，也不建立 Resident 绑定；省略它不会把调用者隐式设为所属对象。

声明包含固定判定槽和可选的 `owner_id` 判定槽，后者只接受 Resident、Lineage、Project。默认方案要求固定槽对“共享”有 admin（目录登记在注销时按归属清理文件，不对所有调用者开放），给出所属对象时另要求对该对象有 contributor；所属对象必须存在且未删除。Workspace 登记后的权限继续按当前权限方案及 decision_8838269736d3 判断。

`operation_id` 在认证调用者作用域内保存创建身份和进度。同一调用者以相同操作 ID 和相同参数重试，沿用原 Workspace ID 与目录；改用不同路径、归属、标题或创建/接入方式时拒绝。同一请求的传输重试仍遵循 ISA 信封 `idempotency_key` 规则，业务操作 ID 不替代信封键。

CreateWorkspace 要求目标位置不存在；RegisterWorkspace 要求目标是现成目录，不移动、不改名、不覆盖内容。两者都拒绝仍被清理任务占用的位置、冲突登记及落在本机其他实例根目录或区域内的位置。参数非法以 `instruction.invalid_arguments` 失败，位置已占用以 `instruction.conflict` 失败，父目录、接入目录或所属对象不存在以 `instruction.not_found` 失败；权限拒绝沿用 ISA 授权错误。文件系统故障保留创建进度，同一操作 ID 可继续，目录和登记都就绪才返回创建完成。

### `GetDirectoryCleanup`

**读取某个对象产生的文件清理任务，不发起删除，也不改变清理进度。**

| 参数 | 类型 | 必填 | 含义 |
| --- | --- | --- | --- |
| `resource_id` | string | 是 | 被删除或产生清理任务的对象 ID；对象注销后仍用原 ID 查询 |

结果为 `items` 数组。每项包含 `cleanup_id`（清理任务 ID）、`owner_id`（产生清理任务的对象）、`operation_id`（原操作）、`location`（待清理位置）、`actor`（原操作调用者）、`created_at`、`available_at`（下次可尝试时间）、`completed_at`、`attempts`、`last_error` 和 `status`。状态为 `pending`（待执行）、`retry`（等待重试）或 `completed`（已完成）。没有清理任务时返回空数组，空数组本身不证明登记仍存在或已注销。

固定槽在默认方案中免检，领域继续检查可见性：原操作调用者可以读取自己的清理记录；其他调用者必须有对应对象的读取权限，否则返回 `instruction.forbidden`。注销结果与文件清理进度分别报告；清理失败不恢复登记，后台持久重试，重启后继续。该入口不授予对象权限，不提供任意目录清理或管理员重试动作。

### Article 恢复（系统脚本）

原登记证据取自受控历史读取口，精确工具位置、内容摘要、完整输入输出、RegisterResource 成功回执及请求与 Article 结果的身份、路径、项目、主文件必须一致。回执与资源记录的 schema 仅为自述标签；标签不同或缺失不替代任何实际字段、当前权限或独立登记账本的核验，也不触发历史内容改写。没有可靠的原记录或账本材料时继续明确报缺证，不从标签推断作者、权限或身份。

已注销 Article 的原 ID 恢复是针对历史事故的一次性补救流程，依赖登记账本、墓碑和清理记录，不属于通用资源机制，不登记为指令。它由系统脚本 `article_restore` 完成，有两个子步骤：`check`（有界只读证据预检）和 `apply`（原 ID 部分恢复）。脚本源码在 `scripts/article_restore.py`，经站点配置绑定的固定 Portal 运维 Lineage 由 `RunScript` 运行，调用者须对该 Lineage 有 @admin（decision_5ff0cb51ed84、decision_8b510cbd9c58）；脚本取运行记录里的真实调用者（User 或 Resident）交给恢复预检与提交逻辑，原领域核验（Article 或原 Resident 的 @admin、源的 @viewer、目标 Project 的 @contributor）由该逻辑逐项执行；脚本以宿主权限只读观察墓碑、登记账本、保留回执与清理记录，这种观察不是新的指令执行或授权，`arguments.step` 选择 `check` 或 `apply`。两者还须提供：`article_id`、`resident_id`、`ordinal`、`tool_index`、`tool_item_id`、`expected_hash`、`source_address`、`source_version`、`primary_file`、`primary_version`、`project_id`、`target_relative_path`；`apply` 另有 `inheritance_digest`、`decision_resident_id`、`proposal_message_id`、`decision_message_id`。

脚本的行为与证据核验规则不变：`check` 只读，结果固定 `mode=dry_run`、`can_apply=false`，分别报告原工具可证事实、独立登记账本与 HATG 回执，不核定用户是否批准；`apply` 只部分恢复到同一 Article ID，主文件固定 `main.md`，说明“部分恢复”和“最终版本未找齐”，不复活 Resident，不伪造原作者或 ACL，共享范围须有真实用户对具体方案的明确决定，最终提交重核源完整递归版本、当前共享范围、权限和路径；返回 `mode=partial_restore`、`final_version_recovered=false`。脚本以该次运行的真实 User 或 Resident 身份逐项核验原 Article 与原 Resident 的 `@admin`、源 `@viewer`、目标 Project `@contributor`；拒绝访问不转换成证据缺失。`apply` 使用运行本身的 `script_run_id` 标识恢复操作。证据规则、目录事务与文件回收见 decision_956154cd02f6、decision_4aa13bc21e8e。

### `UpdateResource`

**按资源类型修改正文或元数据。**

- 参数：`resource_id`、`changes`（要修改的字段）。
- 结果：修改后的资源记录与 `version`。知识条目使用新版本号的字符串；其他类型返回其版本或修改时间，类型没有提供时返回空字符串。
- 修改 Knowledge Provider 管理的知识条目主正文时，可以在调用中附带 `expected_version`（当前版本号）；版本不一致返回 `instruction.version_conflict`。Knowledge 的 `changes.text`（完整文本）与 `changes.body`（仅 Markdown 主文件正文）必须且只能提供一个。`body` 保留服务端锁内读取的元数据，仅由系统推进版本；允许空字符串清空正文，不接受 null，不用于伴随文件、Skill、Article 或版本恢复。版本恢复规则见 decision_3ece26686464。Skill 的文本保存仍沿 Skill 自身生命周期，不能把知识主文件的数字版本与恢复链规则套到 Skill。
- Workspace 只允许非空 `title` 与必填 `expected_version`；版本原样取自 `ResolveResource.result.resource.version`，在同一行锁内鉴权、比较和写入（decision_8838269736d3）。Workbench 使用 `changes.expected_revision`。知识标签配置通过 `UpdateResource` 更新固定单例 `knowledge_tags_7d4e9a2c6f10`，`changes.content` 为完整 JSON 列表字符串，信封中的 `expected_version` 必须来自 `ReadResource`（decision_6591e7793116）。其他类型按自己的字段契约处理；ISA 对不支持信封 `expected_version` 的类型返回 `instruction.invalid_arguments`。

### `UnregisterResource`

**撤销一个资源的登记。**

- 参数：`resource_id`，可选 `preserve_files`（布尔，默认 false）。
- 结果：被撤销的统一 ID。
- 撤销登记后正文是否保留，由该资源类型的 Design 规定。

`preserve_files=true` 仅用于 Workspace：调用者仍须有目标的 `@admin`，目标须持有目录所有权、无 Resident 绑定、无依赖其身份的其他目录产物及重叠占位。成功仅撤销目标登记，保留文件、软链接及链接目标；独立同址或嵌套资源及其绑定、归属保持。旧目标地址失效，不创建文件清理任务，也不自动回收讨论投影。不满足条件时拒绝，不退回普通删除。

Workspace 支持 `UnregisterResource(resource_id=workspace_id)`，要求目标 Workspace 的 `@admin`，类型能力 `unregisterable=true`；个人 AMA 的私有边界仍先行适用，无权限返回 `instruction.forbidden`。目录生命周期遵循 decision_4aa13bc21e8e：绑定、自有引用或其他对象的引用不阻止注销；注销解除使用绑定，已删除身份不得复活，删除 Workspace 不终止其他 Resident 的执行。

来源为 `created` 的目录随对象删除，区域内外采用同一规则；目录中的嵌套登记、接入目录和手放文件随外层目录处理。直接注销 `adopted` 目录只删除其登记并保留文件。区域根、实例根及其上级目录永不删除，软链接只删除链接本身；目录已不存在时仍可完成注销。

注销对象、关联登记和绑定与记录待清理目录在同一次数据库写入中完成，随后返回注销结果。后台清理失败记录原因并持久重试，不回滚登记；未清理完的位置继续占位，创建和接入拒绝，扫描跳过。调用者用 `GetDirectoryCleanup(resource_id=workspace_id)` 单独读取文件清理进度。注销前在事务中重新鉴权，目录登记以权威存储为准；提交后的索引确认继续遵循 decision_b6e74d78f7b6。

### 知识条目文件与迁移

**`CreateKnowledgeFile(resource_id, filename, text, expected_version)`** 在知识条目已登记的附件目录内新增一个文本文件；已有文件用 `UpdateResource`。结果为 `resource_id`、`address`、`version`。

**`UpdateKnowledgeFileName(resource_id, filename, expected_version, operation_id?)`** 在同一目录内重命名主 Markdown 文件，保留资源 ID、标题、正文和附件位置。结果为 `resource_id`、`address`、`filename`、`version`、`operation_id`、`status`、`retryable`、`error`。

**`MoveKnowledgeItems(project_id, items, operation_id?)`** 把一至一百条知识条目和 Skill 迁入目标 Project：`items` 是 `{resource_id, expected_version}` 的列表。迁移保留原 ID、正文、附件和包内相对路径，统一更新归属、版本、目录登记、权限和在线索引。规则见下文“Project 知识迁移”。

三条指令的版本、幂等与恢复语义见 decision_3ece26686464。

### 设备

设备是资源，设备专用操作由下列指令执行，权限由权限系统按指令判定，设备组件不另设检查（decision_d397f2d99f89）：

- Colab 会话的分配与释放不是指令：它是 Google Colab 这一外部产品的操作，由系统脚本 `colab_session`（参数 `resource_id`、`running`、`hardware`，源码 `scripts/colab_session.py`）经固定 Portal 运维 Lineage 的 `RunScript` 运行。`running=true` 分配共享 Colab 会话（消耗 CU）或复用已有同规格会话，`hardware` 必填，取值为 `CPU`、`T4`、`L4`、`G4`、`A100`、`H100`；`running=false` 释放，省略 `hardware`。设备页面先读取运维入口绑定，再以原调用者身份提交 `RunScript`；调用者须对该 Lineage 有 @admin，脚本再以调用者身份确认目标是已登记的设备，会话变更要求对设备有 @contributor（decision_5ff0cb51ed84）。
- `UpdateDeviceSshCredential(resource_id, password)`：保存设备的 SSH 密码凭据，结果只含 `resource_id`、`via_resource_id`、`credential_saved`。
- `DeleteDeviceSshCredential(resource_id)`：删除凭据，结果含 `deleted`。
- `CheckDeviceSsh(resource_id, timeout_seconds?)`：测试连接，结果为 `ok`、`error`。
- `RunDeviceCommand(resource_id, command)`：用设备绑定的 SSH 身份在远端执行命令（30 秒），结果为 `exit_code`、`output`、`truncated`。
- `AuthorizeSshHost(host, hostname?)`：按 SSH 目标别名和解析后的主机名查找登记设备，对所有匹配设备以当前调用者检查“使用设备”权限，返回 `allowed` 和可选 `device_id`；没有登记设备时放行。它只作本次访问判断，不授予权限、不签发凭证，也不发起 SSH 连接。

### 工具

`tool` 资源（decision_68ec875f4384）的登记、修改和撤销使用 `RegisterResource`、`UpdateResource`、`UnregisterResource`，`GetResourceType("tool").contracts` 给出登记与修改的字段契约（`title`、`description`、`usage` 和可选的 `mount`）。工具位于公共内容，所有 User 和 Resident 都能登记、修改和撤销。Portal 自己提供的工具不可修改和撤销，请求返回资源域拒绝原因。本类型不新增指令。

### 工作台保存

- `UpdateWorkbenchPage(resource_id, job_id, base_revision, title?, description?, html)`：保存一次页面生成结果，结果为 `revision`。
- `UpdateWorkbenchReversePlan(resource_id, job_id, plan)`：保存一份反向整理计划，结果为 `revision`。

两条的任务与修订核对见 decision_4bc03b20c30f。

## 资源类型的专用操作

领域操作由各自具名指令声明参数、结果和所需权限。资源类型登记公开资源能力，新增领域指令遵循 decision_898b8911a2ff 的“新增指令的条件”。

- **通用登记受类型政策约束。** 类型允许统一登记且提供者有登记机制时使用 `RegisterResource`；chatroom、paper、search 等政策关闭的类型由各自专用指令创建。统一登记拒绝的域原因是 `resource_type.not_registerable`，ISA 以 `instruction.invalid_arguments` 返回，并在 `details.reason` 保留该原因。修改和撤销登记继续按类型能力使用通用指令。
- **指令只做确定性操作。** 需要模型完成的工作，例如深读论文、解释图表或评审，由承担该职责的 Resident 完成，发起方从应用配置取得目标 Resident，用 `DeliverMessage` 按 `resident_id` 投递（decision_2fe6fd5367fb）。

## 上传

大体量的文件内容不放在指令参数中。上传分两步：先用 `CreateUpload` 取得上传句柄和数据通道地址，再把文件字节写入该地址。上传完成后得到一个上传引用，可以放进消息的内容分段、帖子正文，或作为领域动作（例如 Paper 登记 PDF）的参数。

### 权限实例与资源生命周期

资源登记、修改和撤销登记提交后，ResourceService 同步权限事实；完整事实收集同时使用用户与 Project 登记、协作描述、功能的 `permission.records` 和索引快照，不把索引当作唯一事实来源。权限方案、实例补齐与规则合并以 decision_b820faf42218 为准，默认放置和授权以 decision_600ae27b0538 为准。资源指令没有另一个初始化权限入口。

跨领域提交顺序、提交后失败、索引确认和重读规则统一见 decision_b6e74d78f7b6；本篇只规定 ISA 如何呈现这些结果。

### `CreateUpload`

**开始一次文件上传，返回上传句柄和写入字节的数据通道地址。**

- 参数：`purpose`、`file_name`、`media_type`、`size`，以及可选 `target`（目标工作区或资源地址）。
- 结果：`upload_id`、`ready`，以及数据通道 `upload_url` 和 `expires_at`。文件字节写入完成后上传 ID 才可使用。
- Resident 复制已有资源文件时使用 `CreateUploadFromFile`，传 `source_address`、`purpose` 和可选 `target`。服务按调用者当前权限读取文件，返回已完成的 `upload_id` 和 `ready: true`，无需写入数据通道。
- 两个上传入口都接收已登记的用途标识 `purpose`。应用用途由已安装领域声明，上传 owner 根据当前声明拒绝未知用途，并核验目标权限、字节数和类型。
- 站点用途包括头像（`avatar`，PNG、JPEG 或 WebP，最大 2 MiB，不接受动画），供 `UpdateUser`、`UpdateResident`、`UpdateProject` 和 `UpdateLineage` 设置头像；权限系统让上传只归上传者时（PAR），只有上传者本人能用它设置头像（decision_5bc3fdfc7eec）。帖子图片完成后所有登录用户都可以读取，内容校验为 PNG、JPEG、GIF 或 WebP，最大 12 MiB。上传完成后的字节由所有活跃且已认证的 User/Resident 按上述上传文件引用读取。
- 大小和类型限制由用途决定，以 decision_61e50306cc79 的上传用途契约为准；本篇不另列一份附件容量默认值。服务在写入目标工作区前校验调用者、目标、大小和类型。见 decision_61e50306cc79。`target` 为 Resident ID 时（对话附件），调用者需要能看到该 Resident；其他 `target` 必须是调用者可以修改的工作区或资源地址，否则以 `instruction.not_found` 或 `instruction.forbidden` 失败。图片按文件内容识别类型，Paper PDF 要求内容以 `%PDF-` 开头；使用 `source_address` 复制时同样检查。

上传后的文件是普通文件；Resident 可按实际文件路径使用系统工具删除，无独立的上传删除指令。浏览器移除附件通过上传文件 HTTP 接口完成，文件及保留登记的生命周期见 decision_61e50306cc79。

### `UpdateWorkspaceFile`

**把文本内容写入工作区中的一个文件。**

- 参数：`address`（`<工作区ID>/file/<相对路径>`）、`content`。
- 结果：写入后的内容摘要和修改时间。
- 路径必须位于该工作区内。`address` 只接受 Workspace 文件地址，绝对路径返回 `instruction.invalid_arguments`（weihao 2026-10-18）；页面拿到的链接文件和 Watchboard 配置由服务端给出所在 Workspace 的文件地址（链接文件的 `file_address`、配置的 `address`），不在任何登记 Workspace 中的文件只读。文件的版本令牌是内容的 SHA-256。需要避免覆盖别人刚写入的内容时，可以在调用中附带 `expected_version`（`ReadResource` 返回的文件版本）；内容已经变化时返回 `instruction.version_conflict`，文件保持不变。一般调用不需要提供。

### `CorrectResourceLifecycleAssociation`

按 `scope_id`、`resource_id` 定位错误生命周期关联。固定槽免检，目标 Workspace 仍需 `@viewer`。资源 owner 在目录锁内核验目标是早于本生命周期已登记的持久 Project 根所使用的隐式 Workspace；调用者必须为原生命周期调用者，准入已关闭且不存在活动请求。核验通过后记录原序号、理由、证据与纠正时间，再解除关联；重试返回原审计。此操作不注销或删除 Workspace，不改变其版本，不完成生命周期。原调用者不符、准入仍开、有活动请求、待处理关联缺失或证据不符均拒绝。

### `GetResourceCreation`

以 `lineage_id`、`resource_id` 读取父 Lineage 中尚未完成的 Resident 创建记录，返回 `creation` 中的创建状态与 writer 证据。要求父 Lineage 的 `@viewer`；读取不重启创建或清理。

### `CancelResourceCreation`

以 `lineage_id`、`resource_id` 持久取消尚未登记的创建，要求父 Lineage 的 `@contributor`。可选 `originating_instruction_id` 指向原创建指令，由 owner 读取正式回执核验；调用者不能自行声明 writer 已停止。取消阻止创建继续或重试，只有已有 writer 停止证据时才清理文件。证据不足时保持 pending cleanup，可重试；返回 `creation`，分别报告创建取消与文件清理状态。

## 参数名契约

下表列出 arguments 内的顶层参数名；必填条件、类型和枚举以 GetInstructionSchema 为准。调用信封中的 expected_version、idempotency_key 与 wait_seconds 不列入 arguments。

| 指令名 | arguments 参数名 |
| --- | --- |
| `GetBusinessTask` | `kind`、`task_id` |
| `ListBusinessTasks` | `subject`、`actor`、`unfinished`、`limit`、`cursor` |
| `SetBackendUseScope` | `resource_id`、`use_scope` |
| `SearchResources` | `q`、`resource_type`、`user_id`、`project_id`、`status`、`limit`、`cursor` |
| `ResolveResource` | `address` |
| `ReadResource` | `address`、`max_bytes`、`meta_only`、`preview` |
| `ListResourceFiles` | `address`、`cursor`、`limit` |
| `ListResourceTypes` | 无 |
| `GetResourceType` | `resource_type` |
| `SetResourceTypeEnabled` | `resource_type`、`enabled` |
| `RegisterResource` | `resource_type`、`fields` |
| `CreateWorkspace` | `path`、`operation_id`、`owner_id`、`title` |
| `RegisterWorkspace` | `path`、`operation_id`、`owner_id`、`title` |
| `GetDirectoryCleanup` | `resource_id` |
| `UpdateResource` | `resource_id`、`changes` |
| `UnregisterResource` | `resource_id`、`preserve_files` |
| `CreateKnowledgeFile` | `resource_id`、`filename`、`text`、`expected_version` |
| `UpdateKnowledgeFileName` | `resource_id`、`filename`、`expected_version`、`operation_id` |
| `MoveKnowledgeItems` | `project_id`、`items`、`operation_id` |
| `UpdateDeviceSshCredential` | `resource_id`、`password` |
| `DeleteDeviceSshCredential` | `resource_id` |
| `CheckDeviceSsh` | `resource_id`、`timeout_seconds` |
| `RunDeviceCommand` | `resource_id`、`command` |
| `AuthorizeSshHost` | `host`、`hostname` |
| `UpdateWorkbenchPage` | `resource_id`、`job_id`、`base_revision`、`title`、`description`、`html` |
| `UpdateWorkbenchReversePlan` | `resource_id`、`job_id`、`plan` |
| `CreateUpload` | `purpose`、`target`、`file_name`、`media_type`、`size` |
| `UpdateWorkspaceFile` | `address`、`content` |
| `CorrectResourceLifecycleAssociation` | `scope_id`、`resource_id`、`reason` |
| `GetResourceCreation` | `lineage_id`、`resource_id` |
| `CancelResourceCreation` | `lineage_id`、`resource_id`、`originating_instruction_id` |
| `CreateUploadFromFile` | `purpose`、`source_address`、`target` |
| `ApplyArchiveDrafts` | `archive_id`、`draft_ids` |
| `ApplyArticleCommentAction` | `article_id`、`action`、`thread_id`、`message_id`、`version`、`path`、`start`、`end`、`quote`、`text` |
| `CancelExplanationMedia` | `address`、`sha256`、`quality` |
| `CancelExplanationReview` | `review_id` |
| `CompileArticle` | `article_id`、`from_scratch` |
| `CreateKnowledgeArchive` | `source_kind`、`title`、`project_hint`、`archive_policy`、`user_hint`、`source_text`、`source_items` |
| `CreatePaperArchive` | `owner`、`archive` |
| `CreatePaperArchiveFolder` | `owner`、`archive`、`parent_id`、`name` |
| `DeleteCatalogSemanticSearch` | `resource_scope`、`search_id` |
| `DeleteKnowledgeArchive` | `archive_id` |
| `DeleteKnowledgeDetail` | `kb_id` |
| `GenerateArchiveDrafts` | `archive_id` |
| `GetArticleBuild` | `article_id` |
| `GetArticleBuildPreflight` | `article_id` |
| `GetArticleBuildSettings` | `article_id` |
| `GetCatalogRecord` | `resource_id` |
| `GetExplanationMedia` | `address`、`sha256`、`quality` |
| `GetExplanationPageReview` | `address`、`sha256` |
| `GetKnowledgeArchive` | `archive_id` |
| `GetKnowledgeChat` | `kb_id`、`project_id` |
| `GetKnowledgeDetail` | `kb_id` |
| `GetKnowledgeGraph` | `kb_id`、`refresh` |
| `GetKnowledgeIndex` | `active_only`、`exclude_specialized`、`semantic`、`cursor`、`offset`、`limit`、`refresh`、`wait` |
| `GetKnowledgeItem` | `kb_id` |
| `GetPaperArchiveTree` | `owner`、`archive` |
| `GetProjectDiscussions` | `project_id`、`cursor`、`limit`、`offset` |
| `GetResourceBackupOverview` | 无 |
| `GetResourceIndexStatus` | 无 |
| `GetResourceReference` | `address` 或 `addresses`（二选一，数组最多 100 项） |
| `InstallArticleDependencies` | `article_id` |
| `ListArticleComments` | `article_id` |
| `ListArticleFiles` | `article_id`、`cursor`、`limit` |
| `ListArticles` | 无 |
| `ListCatalogSemanticSearches` | `resource_scope` |
| `ListKnowledgeArchives` | `limit` |
| `ListPaperArchives` | `owner`、`paper_id` |
| `PlacePaperInArchive` | `owner`、`archive`、`paper_id`、`folder_id` |
| `PrepareKnowledgeChat` | `kb_id`、`message`、`purpose`、`project_id` |
| `QueryResourceCatalog` | `q`、`resource_types`、`facets`、`projects`、`statuses`、`attribute_filters`、`cursor`、`offset`、`limit`、`include_attributes` |
| `ReadLinkedWorkspaceFile` | `path`、`meta_only` |
| `RefreshCatalogSemanticSearch` | `resource_scope`、`search_id` |
| `RefreshResourceIndex` | `adapters`、`wait`、`timeout` |
| `RegisterPaper` | `title`、`authors`、`venue`、`year`、`abstract`、`doi`、`arxiv`、`tags`、`project_ids` |
| `ResumeExplanationReview` | `review_id` |
| `SaveArchiveDraft` | `archive_id`、`draft_id`、`content` |
| `SaveKnowledgeDetail` | `kb_id`、`text`、`body`、`expected_version` |
| `SearchArticleFiles` | `article_id`、`query` |
| `SendKnowledgeArchiveMessage` | `archive_id`、`content`、`message_id`、`input_media` |
| `SetPaperFavorite` | `owner`、`paper_id`、`archive`、`favorite` |
| `SetResidentPaperArchiveCollaboration` | `enabled` |
| `StartCatalogSemanticSearch` | `resource_scope`、`query`、`project_id` |
| `StartExplanationMedia` | `address`、`sha256`、`quality` |
| `StopArticleBuild` | `article_id` |
| `SubmitExplanationMediaReview` | `address`、`sha256`、`quality` |
| `SubmitExplanationPageReview` | `address`、`sha256` |
| `SuggestCatalogResources` | `q`、`resource_type`、`limit` |
| `UpdateArchiveCandidates` | `archive_id`、`candidates` |
| `UpdateArticleBuildSettings` | `article_id`、`compiler`、`primary_file`、`use_project_latexmkrc`、`shell_escape`、`auto_compile`、`syntax_check`、`compile_mode`、`error_handling` |

### Project 知识迁移

`MoveKnowledgeItems(project_id=<目标Project>, items=[{resource_id, expected_version}], operation_id?)` 统一完成普通 Markdown Knowledge 的项目归属、主文件和伴随目录、版本审计、目录登记、权限事实与在线索引迁移。一次接受一至一百条不同 ID，必须携带各条目当前版本；限 created 登记、Project 类型目录内的平面主 Markdown 与 `<ID>/` 伴随目录，同一文件系统；adopted、Skill、Experiment、跨文件系统和含独立资源或保留登记的伴随目录不适用。默认权限要求源、目标 Project 与源知识条目的 contributor 权限。

`operation_id` 可省略，省略时从调用者、目标和条目版本列表稳定生成；重试保留相同参数。结果给出 `operation_id`、`status`（`completed` 或 `partial`）、已提交的 `committed`、未提交 ID 列表 `pending`、索引确认 `projected` 与可选 `error`。部分完成时沿同一操作继续，已提交版本不重复增加；指令幂等键只重放旧回执，继续处理应使用新的指令调用键。预检、恢复与并发语义见 decision_3ece26686464。
