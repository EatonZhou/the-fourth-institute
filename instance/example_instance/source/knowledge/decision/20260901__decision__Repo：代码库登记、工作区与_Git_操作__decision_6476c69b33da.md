---
kb_id: decision_6476c69b33da
type: decision
project: AI员工
created_at: '2026-09-01'
version:
  number: 52
  created_at: "2026-09-01"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T19:21:33Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 9
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/resource_provider.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/http.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/git/checkout.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/git/git.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/git/state.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/git/network.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/workspace_files.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/git/history.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/workspace_operations.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/workspace_overview.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/workspace_statistics.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/workspace_ai.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/workspace_auto_commit.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/workspace_descriptions.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/git/credentials_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/templates/repo_workspace.html
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/repo/static/repo_workspace.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/resource_identity_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/registry_sync.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/serve_management_portal.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_resource_identity_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/repo/test_repo_workspace_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_repo_credentials_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/repo/test_exported_repo_source.py
  related:
  - decision_36f46b395d8e
  - decision_ad3e21094f14
  - decision_b6e74d78f7b6
  - decision_34158fdd4078
  - docs/accounts/model-api-registry.md
  - decision_956154cd02f6
  supersedes: []
  derived_from: []
---
# Repo：代码库登记、工作区与 Git 操作

Repo 页面（`/resource/repo`）是 Portal 中管理代码库的地方。Repo 是 repository（代码库）的简称；Git 是记录文件版本和协作历史的系统。页面分两层：**Repo Board** 列出当前用户有权访问的代码库；**Repo Workspace** 打开代码库的实际内容根，用户可以浏览目录、README 和文件；Git 来源还支持查看改动、阅读提交历史、切换分支、提交和与远端同步。

Repo 也可以明确登记为不附带 Git 工作副本的导出源码树：它保留统一 ID 与资源文件地址，同时提供 ResourceService 文件读取和 Repo Workspace 只读浏览。文件编辑、提交、历史、分支和远端操作只适用于 Git 来源；导出源码不会因所在目录或祖先存在 `.git` 而获得这些能力。

本 Design 说明 Repo 的身份与登记、两类内容来源、两个页面、文件与 Git 操作的边界，以及每位用户私有的远端凭据。Article 也使用 Git，但只作用于文稿目录，见 decision_956154cd02f6；资源登记指令见 decision_ad3e21094f14。

## 核心概念

- **Repo**：一个代码库在 Portal 中的登记，身份为 `repo_<12 位十六进制>`。代码库移动位置或更换远端时，ID 不变。
- **Git checkout**：磁盘上含有 `.git` 的实际工作目录。Git 来源的 Repo 可以登记多个 checkout，登记中选定其中一个作为**主 checkout**；Repo Workspace 的全部操作都在主 checkout 内进行。导出源码复用 `canonical_checkout` 字段表达唯一内容根，不表示本地 Git 能力。
- **Repo 登记**：ResourceService 在 PostgreSQL 的 `repo_records` 中为每个 Repo 保存一条当前登记，`project_ids` 由同一行的原始 JSONB 派生，扫描更新保留其他生产者的扩展字段，采用 `tfi.repo`，保存来源类型、内容根，以及适用时的 checkout、远端、所属 Project、简介、推送策略和 SSH 私钥引用。
- **远端（remote）**：登记的远程仓库。`fetch` 取回远端信息，`pull` 把远端变化合并到当前分支，`push` 把本地提交发送到远端。
- **推送策略**：登记中的开关，决定自动提交之后是否继续 push。它不绕过远端自己的权限。
- **Git 凭据**：每位 Portal 用户私人保存的远端认证信息（HTTPS 的访问令牌或 SSH 口令），认证解密后核对凭据 ID、账号归属、协议、匹配对象、凭据类型、状态和秘密值字段。格式标签仅作描述，读取保留原记录。凭据加密目录为 `portal_paths` 的 `secrets_dir/repo-git-credentials`；密钥路径为 `secrets_dir/repo-git-credentials.master-key`，二者不由环境变量配置。任何接口都不返回其中的秘密内容，只返回凭据 ID 和脱敏的匹配信息。
- **Git 常用词**：分支（branch）是一条可以切换的提交线；标签（tag）标记一个提交；`HEAD` 是当前检出的位置；diff 是文件变化；blame 逐行显示最后修改它的提交和作者；已跟踪（tracked）文件是 Git 在管理的文件，未跟踪（untracked）文件是新出现、还没加入 Git 的文件。

## 内容来源与稳定文件地址

`source_kind` 是 Repo 记录中的稳定语义，不是临时安装开关。增加该字段不改变 `tfi.repo`、原 Repo ID 或 `repo_<id>/file/<相对路径>` 地址。

| 来源声明 | 内容根与存活 | 允许的能力 |
| --- | --- | --- |
| 省略 `source_kind`，或值为 `git_checkout` | 沿用有效 Git 工作副本规则；任一副本有效即可保留登记 | 资源文件读取及原有 Repo Git 工作区能力 |
| `source_kind: exported_tree` | 必须明确提供非空、绝对路径 `canonical_checkout`；只认这个目录，不要求 `.git`，不回退其他 checkout | 通过 ResourceService 读取根内文件，并在 Repo Workspace 浏览概览、目录、README 和文件；文本与 YAML 均可读 |
| 其他值，包括空值 | 拒绝该声明；核对时保留原记录并报告验证错误 | 不猜测来源，不降级或自动改类型 |

导出/导入生成端须明确写入 `source_kind: exported_tree`、安装后物化的唯一 canonical 根，以及 `checkouts: [{"path": 同一规范根}]`；清空本机 `remotes` 和 SSH 私钥引用，关闭推送。checkout 不携带来源仓库的 `git_common_dir`、`head` 等本机 Git 状态。需要保留的来源版本可以放在普通溯源字段中，不参与本机身份匹配或能力判断；源记录不因此被改写。模板中的安装路径变量必须先物化为目标绝对路径，运行时不解释占位符。

导出源码按以下边界读取和维护：

- `repo_<id>/file/<相对路径>` 沿用 ResourceService 的身份、权限、路径校验与根目录包含检查；绝对路径、向上越界或经符号链接逃出根目录的访问被拒绝。导出类型不放宽匿名或无权读取。
- `repo_<id>/commit/<40 位 SHA>/file/<相对路径>`、文件写入、diff、历史、分支、提交、同步和远端设置明确拒绝导出源码。即使根自身或祖先存在有效 `.git`，也不借用该仓库提供能力；只读浏览不生成虚假的分支、提交、干净工作区或同步状态。
- 来源类型和根由 Repo 领域统一判断。导出身份只以 canonical 路径参与登记匹配；残留的来源远端、Git 目录或其他 checkout 不参与。普通 Git 自动扫描或手动登记不能把它静默合并、改类为 Git Repo。
- 根缺失或不再是目录时，按正式资源注销流程处理；权限、读取错误或声明损坏不作为已删除事实。自动清理与 Article 分类边界见 `decision_36f46b395d8e`。普通 Git 的失效规则保持不变。
- 这一合同不要求创建伪 `.git`，不关闭自动核对，不按某个 Repo ID 特判存活，也不通过修改源记录或目标业务表绕过正式登记流程。

## Repo Board

首次打开 Repo 时显示看板。从资源导航返回时，按当前浏览器和账号恢复离开时的看板搜索、筛选、滚动位置，或回到仓库的文件、开发工作台、Commits 等标签。主动打开指定地址时以地址为准。已失效的历史文件回退到仓库根目录，仓库不可用时回到看板。

| 区域 | 内容 |
| --- | --- |
| 工具栏 | 搜索框（按名称、简介、Project 或 ID）、语义检索、Project 筛选、刷新、“全部 AI 提交”、Board / Workspace 切换 |
| Repo 卡片 | ID、名称、Project、最多两行简介、远端、最近变化和自动提交状态，以及打开 Workspace 的入口 |
| 注册窗口 | 明确选择 Git 仓库或导出源码、填写内容目录与 Project；仅 Git 来源可确认初始化 Git |

- 列表从资源索引分页读取（每页最多 500 条），直到取得当前用户可见的全部 Repo。搜索或筛选条件改变时，页面取消旧请求，旧结果不会覆盖新结果。
- 自动提交状态每批最多读取 120 个 Repo。状态或简介读取失败时，卡片照常显示，并提示该部分不可用。缺少简介的 Repo 由页面批量请求生成简介。
- 配置远端地址只证明远端已登记。卡片显示“已配置远程”，不能仅凭 ahead/behind 缺省或为零宣称“已同步”；领先、落后数量仍按本地 Git 状态显示。
- “全部 AI 提交”为当前列出的、有改动的 Repo 逐个执行 AI 提交（见下文）。
- 卡片高度由内容决定：简介最多两行，同一行卡片可以对齐，但不为对齐留出大块空白。

## Repo Workspace

Workspace 按概览声明的能力呈现操作。Git 来源顶部按可用空间组织紧凑导航：空间充足时，Repo 名称、状态、工作视图标签与全局操作共用一行，标签位于名称右侧；空间不足时导航换到下一行，保留可读字号、完整标签及数量，窄屏可横向浏览标签。当前分支与文件操作紧邻其下，不为导航预留多余空行，可用操作保持可见。

导出源码提供 Code 浏览和开发工作台的只读编辑、目录、Markdown 预览与聊天；有 contributor 权限者还可以在隔离缓存中编译 LaTeX，源码仍为只读。Git 专有标签、分支切换、提交、同步、History、Blame 及新建、编辑、删除入口隐藏，相关快捷键不发出请求。旧链接若指定 Git 专有标签，页面先取得概览能力，再回到 Code，继续按原目录或文件浏览。界面隐藏不能代替后端拒绝。

| 标签 | 内容 |
| --- | --- |
| Code | 文件树、文件查找、README 与概览、文本或 Markdown 预览、编辑入口 |
| 开发工作台 | 可分组、拖动和恢复布局的文件导航、常驻源码编辑、Markdown/LaTeX 预览与 Chat Workspace |
| Changes | 改动文件列表（已暂存、未暂存、未跟踪、冲突）、diff、提交说明和“Commit”按钮 |
| Commits | 分页的提交列表，可以按版本、标题、作者、SHA 筛选；提交详情和其中的改动 |
| Branches | 当前分支、其他分支、标签和上游分支；可以新建或切换分支 |
| Settings | 远端地址、推送策略、SSH 私钥引用，以及当前用户的凭据列表（脱敏） |

- 文件树是 Code 页的主体，About 是可以调整宽度的辅助侧栏。标签页的页级操作（筛选、新建、选择版本、刷新）放在导航下方的独立工具行，不挤占名称与标签的同一行；内容区不再重复标签名称。
- 文件编辑、新建分支、AI 提交进度、Git 认证和快捷键帮助都在单独的浮层中打开，浮层的关闭按钮只关闭当前操作。
- 从其他标签页回到 Code 时，如果当前目录或文件还没有载入，页面按地址栏中的路径重新读取。
- Settings 的远端表单按可用宽度排列输入项；窄视口改为单列。输入框的边框与内边距计入列宽，控件保持在所属列内，相邻输入项不重叠。
- 保存远端、推送策略或 SSH 私钥引用失败时，显示错误并恢复提交前的控件可用状态；保留未提交的表单值，用户可以直接修改或重试，无需刷新页面。
- 这些设置保存成功后，如果回执中的 `index_projection.status` 为 `unconfirmed`，页面同时显示保存成功和搜索索引尚未确认更新的提示，说明搜索结果可能暂时显示旧信息、无需重复保存；索引等待失败不会把已经完成的保存显示为失败。

## 开发工作台

开发工作台在 Repo 身份下组合正式 Panel Package，遵循 decision_538e155e1102。文件树、文件名搜索、源代码管理、源码编辑、预览和聊天各自拥有 DOM、样式、运行状态与公开接口；Workbench 管分组、拖放、显隐、尺寸及布局持久化。默认左侧为导航工具标签组，中间为代码与预览标签组，右侧为聊天。用户可以将任意面板拖到另一侧或下方，也可以合并回标签组。文件树、搜索、源代码管理、代码、预览、聊天和刷新入口集中在左侧活动栏，桌面视口不再为这些工具占用顶部按钮行；窄屏按通用活动栏协议排列。图标提供标题和可访问名称，聚焦面板现有位置，不重置布局。

导航工具面板的最小宽度为 140px，整个导航标签组使用同一宽度下限。Ctrl+B（macOS 也支持 ⌘B）在开发工作台中隐藏或恢复独立的导航工具组；隐藏时收回左侧活动栏，保留当前标签、拖动宽度和面板状态，点击当前导航图标也可切换。编辑器内可使用此快捷键，聊天、搜索及其他文本输入保留自身的快捷键；工作台不可见或布局锁定时不响应。用户将导航与代码、预览或聊天合组后，该混合组不作为侧栏整体隐藏。显隐通过 Workbench 的正式布局能力完成，不另存第二份布局或重建编辑文档。

宿主只将 Repo 的文件、差异、编译和聊天服务接到面板公开回调。编辑文档由 source-editor 单独持有，不在宿主保存第二份可编辑状态。每个文件标签保留自己的编辑实例、选区、撤销历史与阅读位置；面板移动和切换 Repo 浏览标签不销毁缓冲区。打开文件、视图位置和未保存草稿按用户与 Repo 范围随 Workbench 状态恢复，不跨 Repo 混用。源码保存仍是显式操作（按钮或 Ctrl/Cmd+S）。

保存始终携带读取时的 expected_hash，并直接采用写入接口在同一 checkout 锁内返回的内容与摘要。请求期间继续输入的内容保持未保存。外部文件检查在工作台可见时定时、窗口重新聚焦及手动刷新时执行：无草稿文档更新到磁盘版本；有草稿则保留本地内容，标记冲突并提供磁盘与本地的 Monaco 差异比较。用户可以接受磁盘版本，或在比较后按最新已确认摘要保存本地版本；再次发生并发变化仍返回冲突。源代码管理面板查看 Git patch 与这种未保存冲突比较是两个公开操作，均不提交或丢弃文件。

Repo 与 Article 的整文件快捷键统一为 Ctrl+Alt+Enter（macOS 为 ⌘⌥Enter），选区默认由鼠标自动加入。两者通过共享 PortalCodeEditor.bindSelectionCommit 识别鼠标选择完成，恢复或程序定位不触发。鼠标完成源码选区（松开主键且存在非空选区）后，源码编辑组件通过 onSelectionCommitted 公开回调把该次选区快照交给 Repo 宿主；恢复选区、程序定位与拖动中的中间选区不触发自动引用。宿主把最新选区加入共享 Chat Workspace 草稿，不切换面板、不移动编辑焦点、不发送消息。再次选择替换前一个自动引用；用户显式加入的引用和已有输入保留。聊天未就绪时等待同一次初始化，过期选区不覆盖新的选择。

工具栏“选区加入聊天”和右键“加入聊天”仍可显式加入并聚焦聊天；对当前自动引用执行显式加入会将其保留为普通引用。“文件加入聊天”及 Ctrl+Alt+Enter（macOS 为 ⌘⌥Enter）通过 onFileReference 加入当前聚焦文件的完整缓冲，包括未保存修改，不要求先选中或保存。选区引用包含 Repo ID、工程目录、分支、文件路径、基准 hash、脏状态、行列范围及所选原文；整份文件引用包含相同版本信息与完整 content，selection 为空。引用的行号元数据只描述真实选区；整份文件引用不设置行号范围，Composer 的标签与发送文本均显示文件路径，不附加 L1 等选区标记。宿主不读取 Monaco 私有状态。

Chat Workspace 的 addReference(reference, {focus, replaceId}) 由 Composer 统一管理引用、输入标记与撤销；focus=false 时不改变当前焦点或浏览器选区，replaceId 仅替换尚在草稿中的指定引用，撤销恢复替换前的内容，其他上传附件仍保留最新状态。Repo 页面必须加载共享 PortalFileLinks，供聊天历史与发送后消息的文件、图片引用解析使用。实际发送继续走资源讨论的 Resident 创建、身份与权限流程。AI 对仓库的修改由相同的文件刷新与冲突规则反映到编辑器和 Git 列表。

Repo 根是目录资源。新建讨论 Resident 的默认名称优先采用资源 title，其次采用仓库登记 name，仅在两者均缺失时回退到目录名；已有 Resident 的名称不会在打开聊天时自动覆盖。聊天读取、准备和发送均通过 ResourceService 按当前 actor 解析 Repo 的身份与内容根，再以仓库元信息构造上下文，不对根目录调用字节正文读取。首次读取仅返回可用聊天状态，不创建 Resident 或发送消息；显式设置和发送继续沿既有资源讨论流程。每次调用重新检查资源权限，权限撤销不能通过已有聊天身份绕过。

### Markdown 与 LaTeX 预览

Markdown 预览即时显示当前编辑草稿；相对图片和内部文件链接按 Markdown 文件所在目录解析为同一 Repo 的稳定文件地址，内部文件点击回到编辑器。显示预览不会保存或编译。

LaTeX 预览有明确的主文件输入、编译器选择和编译动作。打开包含章节的 tex 文件时可指定真正的主文件；用户手动选定的主文件在切换章节时保留。编译前等待全部源码草稿保存完成，存在冲突或保存失败则不发起编译。编译器留空时从主文件 TeX program 提示推断，缺省 pdflatex。界面区分保存、编译和 PDF 加载，显示编译日志；旧的异步结果不得覆盖另一个文件或已销毁面板。

Repo 与 Article 使用同一个 LaTeX 构建实现：调用方分别提供源目录、主文件、构建目录和报告持久化，不为 Repo 注册 Article。共享机制位于 `management_common/latex_*`，不依赖 Article 登记、设置或报告存储；两类适配器分别持有独立 `BuildRuntime`，同名构建和停止请求不共享活动状态。Repo 继续拥有快照、缓存租约、权限和报告持久化；其预检 `project_ids` 保留空列表，不为源码副本查找 Article 或 Project。Repo 缓存按 Repo、内容根、主文件和编译器隔离，源码副本只复制变化的普通文件，不跟随符号链接；工作目录为主文件所在目录，图片、章节及 BibTeX 引用保持相对路径含义。辅助文件与生成 PDF 留在缓存，用户 checkout 不写编译产物。保留增量构建依赖，不变的稿件不强制重建；显式 from_scratch 清理构建缓存。构建不执行项目 rc、不启用 shell-escape，BibTeX 输出只授权到本次构建目录。

构建失败保留上次有效 PDF，并返回本次错误日志；可读 PDF 与本次编译成功分别表示。预览读取缓存与 PDF 需要 viewer，触发编译需要 contributor，导出源码同样可用隔离编译而不获得文件写入或 Git 能力。PDF 地址按主文件稳定，前端附 compiled_at 版本以确保新产物替换旧预览。未编译时显示空态；缓存状态读取不触发构建。

## 登记、发现和打开 Repo

**两类来源都通过 `RegisterResource` 正式登记。注册窗口明确选择 Git 仓库或导出源码，不根据目录是否含 `.git` 猜测来源。Repo 领域拥有身份匹配、来源类型及内容根；调用者不直接写登记表。**

1. 登记字段为 `path`（内容目录）、`project_ids`、可选的 `source_kind` 和 `initialize_git`。省略 `source_kind` 或明确为 `git_checkout` 时沿用 Git 登记；设置 `initialize_git: true` 时，经用户明确确认才初始化 Git。明确为 `exported_tree` 时，目录必须是存在的绝对目录，服务按上文合同建立唯一 canonical 根、关闭 Git 能力；与 `initialize_git: true` 同时提交会拒绝，未知或空来源也拒绝。导出源码只按规范目录匹配，同目录再次登记复用原 ID、创建信息及目录归属；不能覆盖已有 Git 身份或静默改变来源。登记事务复用资源目录的占用和清理检查。
2. 登记必须明确所属 Project；公共内容在 `project_ids` 中单独给出 `@public`。已作为 Article 登记的文稿目录不能再登记为 Repo。两类来源均按目录与路径协议 decision_4aa13bc21e8e 记录实际目录归属；显式登记与扫描登记不作创建方式分类。注销 Repo 时清理它拥有的 checkout 及范围内嵌套登记，目录外的独立资源和未登记邻居不受影响；不能以外部路径、历史 adopted 分类或 Workspace 绑定推断文件保留。仅解除 Resident 的使用关系应解除 Workspace 绑定，不注销资源。
3. 对 Git 来源，checkout 的路径、Git 目录（`git_common_dir`）或身份远端与某个已有 Repo 相同时，加入该 Repo；同时对上两个 Repo 时拒绝登记；都对不上的新代码库获得新的 Repo ID。单个 checkout 失效时，只要还存在有效副本，Repo ID 与登记继续保留；全部 checkout 均已失效时，自动核对按生命周期合同注销 Repo；注销与后台文件清理分别遵循 decision_4aa13bc21e8e 的归属边界，不按扫描或显式登记方式推断文件保留。检查无法确认有效性时保留登记并报告错误；生命周期规则见 decision_36f46b395d8e。
4. Git Repo 的设置修改使用 `UpdateResource`，`operation` 取以下三种之一：`set_remote`（远端名称、地址和推送地址）、`set_policy`（推送开关）、`set_ssh_key`（SSH 私钥引用）。
5. 两类来源均通过 `UnregisterResource` 注销。服务按 decision_4aa13bc21e8e 在注销事务中注销资源身份及其范围内的嵌套登记和绑定，并持久保存所属内容目录的清理任务；目录外的独立资源和未登记邻居不受影响。登记注销与后台文件清理分别返回状态；清理失败保留任务并重试，不恢复登记。自动登记按规范目录位置保存忽略记录，已注销或待清理的资源不会被扫描重新登记。

## 迁移后恢复丢失的登记

代码库移动时应先沿原 Repo ID 完成登记路径维护，再恢复自动核对。若原登记已因旧路径失效而被注销，管理员或拥有原身份修改权限的维护者可以通过 `UpdateResource` 对原 ID 使用 `operation: restore_registration`，依据已保存的成功 `ResolveResource` 回执恢复同一代码库。此操作只支持 Git 来源；普通登记与自动发现继续沿原规则分配或匹配身份。

恢复请求包含 `evidence_address`、`evidence_sha256`、非空 `reason`、完整 `checkout_moves: [{from, to}]`，以及 `replacements: [{resource_id, expected_sha256}]`。证据地址由 ResourceService 按当前 actor 读取；SHA256 固定回执字节，回执的原 ID、类型、来源、创建时间必须与恢复对象一致。维护者负责以迁移记录证明路径映射；服务不从名称或近似路径推断关系。此回执是保留的核对材料，不是可自行生成的授权凭证，读取证据和修改目标仍分别检查当前权限。

每个旧 checkout 必须恰好有一个显式目的地。目的地须为真实 Git 根并属于一个逻辑代码库；原有身份远端必须一致，已记录的历史提交须仍可从对应 Git 对象库读取。若登记 HEAD 已过时且该提交不可读，可另给 `revision_evidence: {address, sha256}`：它必须是同原 Repo ID 的成功工作台 Resolve 回执，`application.commit` 为完整冻结提交、与 `application_build.commit` 一致且构建为 ready；该提交必须在每个目标 checkout 的 Git 对象库中存在。证据仍按当前 actor 读取并核对完整字节 SHA，恢复记录保留其地址、摘要、来源指令、工作台与提交及不可读的旧 HEAD。不接受裸提交、名称相似或跳过历史校验开关。原主 checkout 对应的新位置继续作为主 checkout；Repo ID、创建时间、名称、Project、描述和策略等历史元数据保留，Git 现场信息重新读取。

同一目的地若已被自动登记为新 ID，调用者必须明确列出这些重复登记，并持有它们的注销权限。`expected_sha256` 对完整规范资源记录按 UTF-8、键排序、紧凑 JSON（不转义 Unicode）计算；任何字段变化都会拒绝恢复。冲突集合必须与声明完全一致；包含恢复范围外 checkout 的记录不得移除。其他 Repo 和工作台引用保持不变。

原身份已经存在、被正式删除、仍有用户主动注销的忽略记录，或证据、映射、权限、冲突检查失败时，操作拒绝且登记不变。旧身份恢复、已确认重复行移除与恢复记录在 ResourceService 的同一登记事务中提交；恢复记录保存操作者、原因、证据摘要、原登记及被替换记录。随后复用正式权限与索引更新。重复提交同一请求复用恢复记录；若登记已再次变化则报告冲突。过程不创建别名、不复制内容、不修改 Git 或重写应用引用。

## 浏览代码和历史

**viewer 可以读取 Repo 内容根内的文件；Git 来源还可以读取改动和历史。导出源码的内容根只取明确登记的 canonical 路径，不回退其他 checkout。**

- Workspace 概览包含 `source_kind` 与 `capabilities`。`browse_files` 表示目录和文件浏览；`git` 表示 Git 查询及操作；`write_files` 同时受来源与目录写权限约束；`search_files` 和 `statistics` 表示当前以 Git 文件清单计算的可选查找与统计。导出源码仅声明 `browse_files: true`，其余为 false。页面先读取概览，再请求允许的标签数据，不向不支持的查找或统计接口发请求。
- Git 概览继续包含当前分支、工作区状态、分支与标签、脱敏的远端地址、推送策略和最近提交；Code 页显示目录后异步加载短时缓存的 About 统计。导出概览和目录不调用 Git，`head`、`status` 为 null，分支、标签、远端为空；目录直接枚举 canonical 根内内容，文件只返回内容及文件元信息，`editable: false`。两类目录接口都不等待统计扫描。
- 文件树默认每页返回 1,000 个直接子项；`cursor` 与正整数 `limit` 支持续读，返回 `entries`、`next_cursor` 与 `truncated`，末页游标为空，无目录总数上限。目录在前，以名称 casefold 和原名称排序，游标绑定 Repo、相对目录和目录身份；每页重核当前权限。新增名称在已翻过的键之前时需刷新首枚举。页面按需“加载更多”，保留已读条目及失败重试，切换目录后迟到响应不覆盖当前树。文件读取只返回 2 MiB 以内的文本，二进制文件和超限文件不按文本返回。文件名查找最多返回 120 条结果，返回匹配路径与所在目录，不返回内容行号或摘录。
- 提交列表支持按路径、数量、偏移和版本读取；提交详情和 diff 都有大小限制，diff 超过 2 MiB 时截断并标记 truncated，响应保留可用部分。
- 服务先规范化相对路径，拒绝绝对路径、`..`、反斜杠、`.git`，以及解析后位于内容根之外或经目录别名进入 `.git` 的目标。符号链接自身最多返回链接元信息，不读取目标字节；README 不跟随符号链接；普通文件入口拒绝设备、管道等特殊文件。

## 编辑文件

**Git 来源的 contributor 可以在主 checkout 内保存、新建、删除和移动文件；保存时可以附带读取时的内容摘要，防止覆盖别人刚做的修改。**

- 读取文件时返回内容摘要。保存时带上它（`expected_hash`），服务在写入前比较：不一致时返回 409，页面提示重新读取；不带时直接写入。
- 同一 checkout 的保存、新建、删除和移动按顺序执行；文本以临时文件替换的方式写入。
- 新建时目标已经存在返回 409；移动只能在主 checkout 内重命名。
- 移动普通文件可以携带读取时的 `expected_hash`，在同一 checkout 锁内先核对源文件当前摘要，再改变目录或路径；冲突返回 409，源文件、新内容及目标路径保持原样。省略摘要的独立移动继续沿原合同执行，目录移动不能使用文件摘要。
- 编辑器同时修改路径和内容时，先带源摘要请求移动，再保存内容。已确认移动后，编辑器立即把当前文档身份改为真实目标路径；后续保存失败仍保留草稿并明确已移动的位置及重新打开核对入口。移动与内容保存是分别提交的操作，不能把部分完成显示为全部成功，显式重试也不能再次移动已经消失的旧路径。结果未知继续先读取实际对象，不无脑重投。
- 新建、删除和移动没有请求编号。结果不确定时，调用者先重新读取目标状态，再决定是否重试。

Windows只读文件在创建含内容的保存临时文件前拒绝写入，并明确提示由文件所有者解除只读后重试；目标只读属性与ACL不作修改。不能先把只读模式复制给临时文件，再在替换失败后因临时文件也只读而遗留草稿。拒绝保存继续保留编辑器草稿与原文件，解除本次只读前提后可沿原摘要正常重试。

## 提交

**手工提交把当前全部改动提交为一次提交；AI 提交由模型写出提交说明，再按推送策略决定是否推送。**

- **手工提交**：Changes 页中的“Commit”把工作区中全部改动（相当于 `git add -A`）提交，说明不能为空，没有改动时不创建空提交。
- **AI 提交**：服务先读取工作区状态和 diff。发现疑似包含密钥的文件时立即停止，不把内容发送给模型。随后由登记的模型接口写出标题和原因，创建本地提交。推送策略开启且登记了远端时继续 push。模型失败返回 502，Git 命令失败返回 422，工作区冲突返回 409。
- **推送被拒**：远端拒绝写入时，本地提交保留，服务自动关闭该 Repo 的推送策略。

## 分支、同步与认证

**用户可以新建或切换分支，并对登记的远端执行 fetch、pull 或 push；需要认证时，服务只使用当前用户自己的凭据。**

- 有未提交改动或 Git 冲突、切换不安全时，切换失败，工作区保持原样。
- 同步只针对登记中的远端；页面和错误信息中的远端地址都经过脱敏。
- **凭据匹配**：服务只把匹配的凭据交给这一次 Git 命令。HTTPS 按协议、主机和用户名匹配，有用户名时优先完全匹配；远端地址没有用户名时，只有该主机恰好有一条候选凭据才自动使用。SSH 通过登记的私钥引用执行，私钥内容不会出现在命令输出中。
- **缺少凭据**：返回 409，错误码 `git_auth_required`，附带协议、主机、可选用户名和提示。页面打开认证浮层，用户输入令牌或口令并选择是否保存；用户在浮层中确认后，页面把该凭据（`credential`，以及是否记住的 `remember_credential`）随原来的 `sync` 请求再提交一次，只有勾选记住才持久保存。服务端不会自行重试。
- **认证被拒**：远端明确拒绝时，服务把该凭据标为无效并清除保存的秘密内容，之后不再自动使用它。
- **删除凭据**：按凭据 ID 删除，重复删除返回同样的结果。

## 丢弃改动

**用户确认“Discard”后，服务恢复全部已跟踪文件，并删除主 checkout 内的未跟踪内容。**

这是多个 Git 步骤，没有整体回滚：某一步失败时，已经完成的步骤保留，服务返回执行后的真实工作区状态。

## 权限

- Repo Board、读取和自动提交状态只包含当前用户有权访问的 Repo；读取 Workspace 需要 viewer 权限。
- 保存文件、提交、切换分支、同步、丢弃和管理凭据需要 contributor 权限。
- 凭据只属于保存它的用户，其他用户看不到，也不会被使用。

## 组件与流程

| 组件 | 位置 | 职责 |
| --- | --- | --- |
| Repo 页面 | `management_portal/features/repo/templates/repo_workspace.html`、`static/repo_workspace.js` | Board、按能力呈现的 Workspace 与各浮层 |
| HTTP 路由 | `management_portal/features/repo/http.py` | 校验 Repo ID 与角色，分派读取与写入操作，转换错误码 |
| Workspace 后端 | `management_portal/repo_workspace_*.py` | 检出与路径边界（`checkout`）、Git 执行与状态（`git`、`state`）、网络 Git 与凭据（`network`）、文件读写（`files`）、历史与差异（`history`）、Git 操作（`operations`）、概览与统计（`overview`、`statistics`）、AI 提交与说明（`ai`、`auto_commit`、`descriptions`）；Article 范围的 Git 在 `repo_workspace_scoped_git` |
| Repo 登记 | ResourceService 中的 `resources/providers/repo.py`、`resource_identity_backend.py`；与 Article 共用的 `registry_sync.py` | 登记、修改、撤销登记。`resource_identity_backend.py` 声明 checkout 的匹配键并合并字段，`registry_sync.py` 按匹配键找到已有记录、分配新 ID 并写回 |
| 凭据存储 | `management_portal/resources/git/credentials_backend.py` | 按用户加密保存、匹配和失效 Git 凭据 |

```text
repo_* → Repo 登记 → source_kind
                       ├─ git_checkout → 主 checkout → Workspace 读取 / 写入 / Git
                       │                                  ↘ 访问远端 → 当前用户的凭据
                       │                                               ↘ 缺少：409 认证提示
                       │                                                  保存后用户重新操作
                       └─ exported_tree → 唯一 canonical 根 → ResourceService 文件读取 / Workspace 只读浏览
```

Repo ID 与磁盘路径分开，代码库可以通过明确维护更换位置，Git 来源可以登记多个 checkout，导出源码始终只有一个 canonical 内容根；凭据与共享的登记文件分开保存，秘密内容不会进入共享配置；Git 操作失败时以真实的工作区状态为恢复起点。

## 页面调用者与资源授权

工作区页面通过已安装的 `builtin:repo` 工具读取目录、文件、提交、差异、编译状态和自动化状态，并提交文件、Git、凭据及简介变更。已登记的 Repo ID 确定目标；工作区属主按当前主体核对可见性和写权限。重试写入沿用同一幂等键，回读再次核验访问权。PDF 和原始文件继续走有权限校验的文件入口。

Repo 页面、资源地址跳转及其配套 HTTP API 接受已登录 User 或 Portal 正式签发凭据的 Resident。公共页面鉴权核对 Resident 的当前 Lineage 成员身份；路由将同一已认证 actor 传给资源读取、可见列表、修改和 Git 凭据领域，不把 Resident 转成人类，也不回退到 Cookie 或空身份。模板路由的 Repo ID 与动作参数在鉴权后原样交给领域处理。

无凭据的人类页面请求跳转登录；带无效凭据的请求和未认证 API 明确返回 401。主体存在但身份关系或资源授权被拒绝时返回 403。Repo 列表和读取沿用 ResourceService 的 ResolveResource 权限；文件及 Git 修改、简介生成和凭据管理额外按同一 actor 的 UpdateResource 权限检查目标 Repo。凭据列表也属于管理操作，凭据归属仍仅是当前主体。文档壳可打开不等于其内容可读取，页面内每个领域操作继续独立检查。

鉴权只决定调用者身份，不能扩大 Git 来源的写权限或导出源码的只读能力；来源能力、路径边界和并发语义仍由 Repo 领域拥有。

## HTTP 接口

`{repo_id}` 必须是 `repo_*` 形式，否则返回 404。Workspace 的概览、`tree` 和 `file` 读取接口支持两类来源，沿用相同的资源授权与路径检查。导出源码同时保留统一地址 `repo_<id>/file/<相对路径>`；其他依赖 Git 的查询、可选统计/查找和文件/Git 修改接口继续明确拒绝导出源码。资源文件 200 只证明该读取入口，不能替代 Workspace API、浏览器导航或目标安装后的验收。

**读取**

| 请求 | 作用 |
| --- | --- |
| `GET /api/repos/automation/status` | 指定或全部可见 Repo 的自动提交状态和最近变化 |
| `GET /api/repos/{repo_id}/workspace` | Workspace 概览 |
| `GET /api/repos/{repo_id}/workspace/tree?path=&cursor=&limit=` | 目录直接子项及续读游标，默认单页 1000 |
| `GET /api/repos/{repo_id}/workspace/stats?path=` | Code 页 About 统计（语言、代码行数、工作树大小） |
| `GET /api/repos/{repo_id}/workspace/file?path=` | 文件内容 |
| `GET /api/repos/{repo_id}/workspace/search?q=&limit=` | 搜索 |
| `GET /api/repos/{repo_id}/workspace/commits?path=&limit=&offset=&revision=` | 提交列表 |
| `GET /api/repos/{repo_id}/workspace/commit?sha=` | 提交详情 |
| `GET /api/repos/{repo_id}/workspace/blame?path=` | 逐行归属 |
| `GET /api/repos/{repo_id}/workspace/diff?path=` | 工作区改动 |
| `GET /api/repos/{repo_id}/workspace/latex?path=&compiler=` | 读取主文件的缓存报告；未编译为 idle |
| `GET /api/repos/{repo_id}/workspace/latex-pdf?path=&compiler=` | 读取缓存 PDF，支持媒体范围请求 |
| `GET /api/repos/{repo_id}/workspace/credentials` | 当前用户的凭据列表（脱敏） |

**修改**

| 请求 | 作用 |
| --- | --- |
| `POST /api/repos/descriptions/generate` | 为缺少简介的 Repo 批量生成简介 |
| `POST /api/repos/{repo_id}/workspace/file` | 保存文件，可带 `expected_hash` |
| `POST /api/repos/{repo_id}/workspace/latex` | 以 path、可选 compiler / from_scratch 同步编译；成功返回报告，编译错误 422 带 report，配置/路径 400，资源 404，并发 409 |
| `POST /api/repos/{repo_id}/workspace/entry` | 新建或删除文件、目录 |
| `POST /api/repos/{repo_id}/workspace/move` | 移动或重命名 |
| `POST /api/repos/{repo_id}/workspace/commit` | 手工提交 |
| `POST /api/repos/{repo_id}/workspace/auto-commit` | AI 提交 |
| `POST /api/repos/{repo_id}/workspace/branch` | 新建或切换分支 |
| `POST /api/repos/{repo_id}/workspace/sync` | fetch、pull 或 push |
| `POST /api/repos/{repo_id}/workspace/discard` | 丢弃改动 |
| `POST /api/repos/{repo_id}/workspace/credentials` | 删除凭据（`operation: delete`）；保存凭据随认证后的 `sync` 请求提交 |

登记、修改登记和撤销登记使用资源指令 `RegisterResource`（`resource_type: repo`）、`UpdateResource`、`UnregisterResource`，不使用 HTTP 地址。
