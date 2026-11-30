---
kb_id: decision_8838269736d3
type: decision
project: AI员工
created_at: '2026-07-26'
version:
  number: 54
  created_at: "2026-07-26"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-30T04:31:36Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 9
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/protocol.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/resources/test_resident_workspace_name_projection.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/hatg/test_workspace_resource_rename.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/providers/workspace.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/workspace/store.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_isa_g5_audit_regressions.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/isa/residents.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/lineage/workspace_binding.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/record_domain.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/workspace_domain.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/workspace_storage.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resource_client.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_resident_workspace_storage.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/lineage/handoff_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_resident_folder_creation_contract.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/society_service/test_lineage_handoff_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/repo/test_repo_workspace_backend.py
  related:
  - decision_c616d197abbb
  - decision_5bf5bfbd52cb
  - decision_d19b9909a674
  - thinking_7fa3e2b6c491
  - decision_b3cf5f83de9b
  - decision_721c64f9bdcc
  - concept_43444ecc6c18
  - decision_ccb99a00eebd
  - concept_0c95d76935f7
  - decision_7ef392b5f60d
  - decision_34158fdd4078
  - decision_b820faf42218
  - decision_600ae27b0538
  - decision_4aa13bc21e8e
  supersedes: []
  derived_from: []
---
# Resident Workspace 与使用关系

Workspace 是具有稳定资源 ID 的文件目录。每个 Resident 有一个随其生命周期管理的自有 Workspace，也可以引用独立登记的其他 Workspace。目录归属、目录使用、执行时的 cwd 分别表达，不设置 development、work 等目录类别。

## 基本概念

Society 页的 Workspace 图以工作区卡片为主对象，用稳定 Workspace ID 去重，并展示当前 Resident 的全部实际使用关系。Resident 是只读的小圆形名字/ID标记；点击工作区卡片复用 Navigation 的工作区目录入口，按当前资源权限解析，不改变 Resident 绑定或当前 Chat。图投影、工作区交接连线和局部布局规则见 decision_4adcc1ff2f2c。

目录元信息与目录内容分开读取。尚未加载子项的工作区不能显示为已确认的空文件夹；Navigation 展开它或通过工作区资源打开它时读取实际目录，保留读取错误与重试入口。已有目录内容不被后续仅含元信息的绑定更新清空。

Workspace ID 标识目录资源，路径是该资源当前的位置。自有归属保存在 Resident 上，使用关系保存在绑定表上。默认 cwd 由自有 Workspace 推导；为一次任务选择其他 cwd 不改变归属和绑定。Binding 表达 Resident 对目录的使用关系，不授予读取、写入或注销权限。文件读写由权限端口按文件所属 Workspace 判定：读取问 ReadResource 的 address，保存问 UpdateWorkspaceFile 的 address（decision_b820faf42218 §5.5）。在权限 R 树上，Resident 自有的 Workspace 挂在该 Resident 下，额外绑定的 Workspace 保持自身位置，缺少归属时留在“共享”下（decision_600ae27b0538）。因此对 Resident 或其 Project 的授权可通过树覆盖自有 Workspace，但不会因绑定额外目录而扩展到该目录。文件系统权限、路径边界和个人 AMA 私有规定仍须满足；Binding 不保存另一套 access 或 manage 权限。

## 设计点

### 绑定关系与路径的来源

`workspace.workspaces` 是 Workspace 身份、位置、生命周期的唯一真值，目录来源登记按《目录与路径协议》（decision_4aa13bc21e8e）处理。活跃路径有唯一索引；同一真实目录重复登记返回同一个 ID。路径规范化后保存，拒绝相对路径及文件系统根目录。已删除身份不能复活；资源查询从表投影，搜索索引可以重建。

`resource_registry.registry_documents` 不再保存 Workspace 正文或来源副本。通用资源接口保留 workspace 类型与嵌套文件地址，直接适配专表。关系、权限及展示信息从各自的责任方读取。

### Workspace 根目录互斥

不同活跃 Workspace 的实体根不得嵌套：一个根不能是另一个根的祖先或后代。目录边界按当前文件系统解析得到的真实路径比较，同时检查两个方向；不能只比较字符串前缀、只查候选目录的父级，或用符号链接和路径别名规避检查。创建目标尚不存在时，解析其已存在的最近祖先并保留剩余路径，在实际创建或移动提交前重新确认解析结果。无法可靠确认真实边界时拒绝变更，不将无法读取解释为没有重叠。

创建、登记和迁移使用同一目录约束。在目录协调锁与相应资源事务内，复核目标路径、所有受影响的活跃 Workspace 根及在途目标占位，防止两个并发请求各自检查通过后产生重叠。相同真实目录沿既有身份复用规则返回同一 Workspace ID，不建立第二个身份；不能把祖先或后代目录当作同一目录复用。权限检查及个人私有边界保持，错误不得向无权调用者透露其他 Workspace 的路径、身份或内容。

Workspace 内可以有普通业务子目录，也可以通过同一 Workspace ID 加相对路径引用文件或目录；这些子目录不因此成为新的 Workspace。Resident Folder、Lineage Folder 等系统容器与 Workspace 根是不同概念，容器包含 Workspace 不等于 Workspace 之间可以嵌套。

已有重叠登记不构成新增或迁移时的例外。整改应通过正式目录迁移将各 Workspace 根分离，保持其稳定 ID、资料、使用绑定和归属，并同步路径、资源索引及运行依赖；不得以撤销重建身份、删除子登记或丢弃资料代替整改。旧物理入口退役后不留下兼容软链接或其他隐式入口。未完成整改前仍按各资源的当前权限保护资料，不通过父目录扩大对子资源的访问权。

### 名称更新与版本冲突

Workspace 的名称通过 `UpdateResource(resource_id=workspace_id, changes={title, expected_version})` 更新。`title` 必须为字符串，去除首尾空白后非空且不含 NUL；只接受 `title` 与 `expected_version`。ID、path、自有归属和使用绑定不由此入口修改。已有 Workspace 的 `ensure` 保留当前名称，不用登记或绑定时的旧值覆盖改名。

调用方先通过 `ResolveResource(address=workspace_id)` 取得 `result.resource.title` 与 `result.resource.version`。版本是当前 Workspace 行 `updated_at` 的不透明字符串，原样传入 `changes.expected_version` 或标准请求顶层 `expected_version`，不得由界面计算。两个位置同时提供时沿标准请求规则以顶层值为准。版本为必填非空字符串；成功结果的 `result.version` 与 `result.resource.version` 相同，资源记录直接由已提交行投影，不依赖搜索索引。`GetResourceType(resource_type="workspace")` 返回扁平 `result.updatable=true`；名称更新不开放正文或通用登记能力；Workspace 的注销由下述独立入口提供。

WorkspaceStore 在同一事务内对当前行 `SELECT ... FOR UPDATE`，确认未删除、由资源提供器按真实 actor 检查权限，再比较版本并写入 title/updated_at。权限沿当前 permission_system 的 UpdateResource 端口；权限开关关闭仍用当前锁定行的真实路径保留个人 AMA 隐私，已有绑定和归属规则不变。移动、删除与改名竞争同一行；变更版本严格前进，避免时钟回拨或相同时间精度重用旧版本。名称未变且版本匹配时保持版本不变；已删除身份不能改名或复活。

正式 ISA 错误：非法名称、只读字段、缺少或非法版本为 `instruction.invalid_arguments`（400）；普通资源缺少更新权限为 `instruction.forbidden`（403）；缺失、已删除或因 AMA 隐私隐藏为 `instruction.not_found`（404）；旧版本为 `instruction.version_conflict`（409），details 保留 expected_version/current_version。冲突后重新读取并处理差异，不自动覆盖重试。索引未确认或提交后错误沿 ResourceService 既有合同处理，不能解释为领域写入已回滚。本入口只更新 Workspace 元信息，不改变文件正文写入的 CAS 协议。

`GetResident.result.resident.workspaces` 的每一项同时返回 `title` 与 `label`，两者都是 WorkspaceStore 当前名称。目录根投影按自有与额外绑定的全部 ID 一次批量读取当前行，不把名称存入 Resident 关系记录或跨请求缓存；名称更新后下一次读取即显示新名称。只读协议投影应保留这两个字段。路径、使用目的、自有引用与额外绑定保持原有语义；初始化尚未登记 Workspace 行时沿用目录 basename 展示，读取投影本身不登记或恢复身份。

### 自有工作区与默认启动目录

`lineage.residents.owned_workspace_id` 指向自有 Workspace；每个活跃 Resident 必须有一个引用，该引用唯一。自有 Workspace 固定在 `<lineage_folder>/residents/<resident_id>/workspace/`，默认 cwd 由它的当前路径推导。自有 Workspace 不再重复出现在额外绑定表中。

Resident Folder 与 Lineage Folder 是系统目录。文件浏览器可以展示它们，但不把它们冒充 Workspace。目录浏览使用实际 workspace_id，系统目录使用固定 location 标识；不生成 resident_workspace、development、work_1 之类的绑定别名。

### 引用其他目录

`lineage.resident_workspace_bindings` 只保存 resident_id、workspace_id、purpose，主键为两个 ID。路径通过 Workspace 专表批量查询得到。purpose 是用途说明，不参与权限或生命周期判断。

BindWorkspace 先验证存在的绝对目录，再按规范路径取得唯一 ID，并提交使用关系和文档更新任务。同一 Resident 重复绑定同一 Workspace 不产生新关系。绑定不增加角色、scope、managed、default_cwd、binding_origin 等字段。

### 解除绑定

UnbindWorkspace 通过 workspace_id 或明确路径选择额外绑定，只删除使用关系。自有 Workspace 不能被解除；独立 Workspace 即使失去最后一个使用者也保留，目录文件不受 Unbind 影响。

### 删除 Resident、Lineage 与关联 Workspace

Workspace 的生命周期按创建或交接时登记的 owner 决定。Resident 的自有引用与 Workspace owner 必须一致，额外绑定只表达使用；删除 Resident 通过 owner 索引取其拥有的 Workspace 清单，并移除其全部使用绑定。属于其他对象或 Workspace 自己的目录保留，不能以无人引用为由删除。目标拥有的 Workspace 即使被别人绑定也随目标注销，其他使用者只失去绑定。

登记、移动、归属交接与注销同事务维护精确归属和目录保护关系。独立资源根不属于该 Workspace 的可清理内容；旧嵌套关系须在升级中明确登记保护边界，不能在 DeleteResident 中扫描全部 Workspace 或资源根。详见 decision_4aa13bc21e8e「Resident 删除清单」。

**删除通过权限系统授权后，Workspace 的存在或被引用不会额外拒绝 Resident 或 Lineage 删除。** Resident、Lineage 和 Project 删除涉及的执行终止、目录来源、整树删除、嵌套登记与绑定按《目录与路径协议》（decision_4aa13bc21e8e）处理。UnbindWorkspace 只解除关系，不触发目录回收；授权始终由权限系统决定。

注册注销、后台文件清理、持久重试与删除期间的新引用按《目录与路径协议》（decision_4aa13bc21e8e）处理。文件系统错误不复活已删除身份；系统不提供回收站。

关闭原生会话的持久化任务保存该会话的自有 Workspace ID、路径及启动目录快照，删除身份后仍能继续关闭会话；历史 Agent 轨迹继续保存。

### 为一次任务指定启动目录

默认执行从自有 Workspace 开始。接口中允许的单次 cwd 选择只影响该次执行。读取接口返回 default_cwd、owned_workspace、workspace_paths 等派生信息，数据库不再保存同义的路径副本或展示开关。

### Fork、迁移与工作区交接

Fork 创建自己的新 Workspace，并继承来源 Resident 的额外绑定；来源的自有 Workspace 不自动继承。重复保存不会更换已建立的自有 ID。

Resident 或 Lineage 移动保持 Workspace ID，在同一事务内更新位置与归属信息。Project 改名同时读取活跃 Resident 的自有引用和额外绑定，关闭并重定位受影响的 Provider 会话；Workspace 路径改变时推进 updated_at，使资源索引及时刷新。已删除 Workspace 的路径及删除事实保持不变。Workspace handoff 的来源使用 workspace_id 和相对范围；直接使用既有目录保留其 ID，复制目录形成新 Workspace。操作来源及交接结果保存在 handoff 记录中，绑定不再携带来源标签。

## 绑定记录的内容

例如 A 拥有 W1，同时使用共享目录 W2：Resident A 的 owned_workspace_id=W1，额外绑定只有 (A,W2,purpose)。B 可以拥有 W3 并使用同一个 W2。删除 A 后，A 的使用关系清除，W2 与 B 的关系继续存在。W1 的目录删除及 B 的使用绑定处理按《目录与路径协议》（decision_4aa13bc21e8e）处理，B 的执行不因 Workspace 删除而终止，后续访问会得到文件缺失错误。

## 实现说明

### 添加与解除的过程

WorkspaceStore 负责身份、路径、名称及其版本、删除状态。LineageDataStore 负责 Resident 的自有引用与额外使用关系。登记和绑定保存参与调用者事务；绑定按差异更新，不对未变化行执行删除重插。严格拒绝旧字段，运行路径不读取旧 JSON 或分类字段作为回退。

### 批量读取与投影

按 Workspace ID 批量查询目录，避免逐 Resident 调用 ResourceService。按路径查找使用活跃路径唯一索引。文件地址继续支持 `workspace_<id>/file/<relative-path>`，拒绝路径逃逸和符号链接替换。Workspace 索引直接读取专表，以记录数及最新 updated_at 检测新建、改名、移动和删除；不订阅旧 workspace registry 集合，也不读取它的修订号。Resident 与 Lineage 的描述记录仍按各自 registry 集合更新。删除资源不能通过陈旧索引重新暴露文件。

### Workspace 导航与文件预览

一个 Resident 的文件根有四类：Resident Folder、Lineage Folder、自有 Workspace 和全部额外绑定的外部目录。页面从 GetResident 的 `lineage_id` 与 `workspaces` 得到这些根，再用 ReadResource 读取 `<根 ID>/file/<相对路径>`：Resident Folder 的根 ID 是 `resident_<id>`，Lineage Folder 是 `lineage_<id>`，Workspace 是 `workspace_<id>`（decision_ad3e21094f14）。读目录返回直接子项，读文件返回预览或元数据。Resident Folder 与 Lineage Folder 的文件要求对该 Resident 或 Lineage 有 viewer，写在 Project 或“共享”等上级节点上的 viewer 同样适用；Workspace 文件按其 Workspace 资源自身的 ReadResource 权限检查。每次请求从当前登记与绑定解析根，不接受任意绝对目录，不跟随符号链接；解除绑定或删除对象后原地址失效。

Resident 工作台的目录、文本预览和媒体下载同样使用这组地址。原始字节由 `/api/resources/content?address=<文件地址>` 流式读取，每次请求重新检查权限，支持媒体分段读取，不放入指令结果。Resident 专用的读取指令、下载句柄以及旧的 node-workspace 与 agent-workbench Resident folder/file/file-raw 读取入口均已删除。

Workspace 文件读取支持 `<workspace_id>/file/<relative-path>` 地址（ReadResource、`/api/resources/content` 与资源引用）和绝对路径形式的链接文件预览。绝对路径先按登记的 Workspace 路径做最长前缀匹配，再按所属 Workspace 的 ReadResource 权限判定；不属于已登记 Workspace 的路径按权限 R 树默认节点判定。写入统一使用 UpdateWorkspaceFile，只接受 `<workspace_id>/file/<relative-path>`，不接受绝对路径；预览结果的 `file_address` 给出可用地址，`allows.UpdateWorkspaceFile` 决定保存入口。判定只使用调用者自身的权限，Resident 不继承发消息者的权限（decision_b820faf42218）。读取被拒与文件不存在返回相同结果，写入被拒返回 `instruction.forbidden`。共享目录或绑定关系本身不提供额外放行规则，目录访问按同一权限端口处理。

文件路径落在个人 AMA 的 Lineage 文件夹内时，只认这个 AMA 本身：只有登记所有者和代表所有者的 Resident 可以访问，由权限端口在询问权限系统之前回答，管理员、实例中增加的表项和临时凭证都不例外（decision_b820faf42218 第 4 节）。其他 Lineage 的 Resident 绑定这个目录或它的上级目录，不因此获得其中文件的权限；登记在 AMA 文件夹上、无人绑定的 Workspace 也不对他人开放。两类入口都按文件的实际路径（符号链接已解析）判断，资源搜索和 ResolveResource 也不向无权者列出这些 Workspace（decision_bd5217d08c09）。

Workspace 根地址统一导航到 `/lineage?workspace=<workspace_id>`。页面通过统一资源解析读取当前目录，在现有 Workspace 导航树中展示，点击文件使用共享 Preview 完成预览和编辑。仅含 Workspace 的入口保留 Chat 的未选择状态，不显示 Resident、Lineage 或聊天室访问错误。从资源链接打开的 Workspace 与当前 Resident 的绑定具有同一 workspace_id 时，侧栏只显示一棵目录树；保留资源入口的展开状态，切换 Resident 后仍可继续浏览。个人组织的文件夹分组独立保留。该临时导航不会创建个人工作区关联副本；刷新按 ID 重新取得目录位置，已删除资源显示不可用，不进入旧目录。Resident 创建表单的其他工作区路径以及 BindWorkspace/UnbindWorkspace 提供绑定操作。Preview 保存后可在干净的编辑模式下手动刷新，刷新后保持编辑模式并显示最新正文；如果读取期间产生了未保存修改，则保留编辑草稿，不以返回内容覆盖。

### 执行前的检查

校验 Resident 活跃、自有引用存在、路径符合 Lineage 布局。Workspace 不存在或已删除时明确失败。已有存储的读取只依赖该功能实际使用的字段；缺少其他绑定表或描述性元数据不阻断无关读取，也不隐式补建缺失的领域记录。绑定保护覆盖实际存在的关系表，缺少另一张表不能撤掉已有保护。Workspace 退役必须确认完整且启用的绑定栅栏；目录移动必须具有完整绑定关系、持久范围及并发 epoch，缺少任一实际前提均拒绝该操作。已有移动范围继续约束绑定写入，固定快照写入仍须读取真实 epoch；不得以元数据缺失为由放行竞争写入。

### 命令环境中的 Workspace 路径

每轮开始时，执行服务根据当前 Resident 的自有 Workspace 和额外绑定生成路径变量。每个 Workspace 以稳定 ID 对应一个 `PORTAL_WORKSPACE_<大写 ID 后缀>` 变量，值为登记的绝对路径。名称和绑定顺序变化时，变量名保持稳定。

`PORTAL_RESIDENT_WORKSPACE` 指向自有 Workspace。已绑定的目录与所在团队或项目的规范工作目录匹配时，分别提供 `PORTAL_LINEAGE_WORKSPACE` 和 `PORTAL_PROJECT_WORKSPACE`。下一轮使用更新后的绑定，移除已解绑目录的变量。路径变量仅供命令定位文件，读写仍由资源权限与执行沙箱决定。

### Workspace 显式注销

Workspace 支持 `UnregisterResource(resource_id=workspace_id)`，要求目标 Workspace 的 `@admin`；类型能力 `unregisterable=true`，不开放通用 RegisterResource。Workspace 注销的绑定与嵌套登记处理按《目录与路径协议》（decision_4aa13bc21e8e）处理。无权限返回 `instruction.forbidden`，个人 AMA 的私有边界仍先行适用。

Workspace 注销的来源、区域内外目录与嵌套登记范围按《目录与路径协议》（decision_4aa13bc21e8e）处理。注销写入 deleted_at/deleted_by 并推进 updated_at，已删除身份不得复活；目录已不存在时只注销登记。不能用此入口删除区域根目录，也不沿子符号链接删除外部文件。

Workspace 注销提交、后台文件清理、持久重试与进度回执按《目录与路径协议》（decision_4aa13bc21e8e）处理。提交前在事务中仅锁定精确目标活态行并重新鉴权，不锁整张 Workspace 表；范围与依赖由领域权威记录取得，不以搜索索引判断；提交后的索引确认继续使用通用 ResourceService 回执。


### 显式保留文件的 Workspace 注销

`UnregisterResource(resource_id=workspace_id, preserve_files=true)` 表达仅撤销登记、保留全部文件的明确意图；省略 `preserve_files` 或指定 `false` 仍走普通注销与后台文件清理。此选项只接受布尔值，只对支持保留文件的 Workspace 提供；其他类型、非法值或核验失败均拒绝，不退回普通删除，也不在普通删除遇到路径错误时自动切换模式。

保留模式仍要求真实调用者对目标拥有 `@admin`，并遵守个人私有边界和版本前提。在目录协调锁和目标行锁内重新核验：Workspace 仍活跃且目录属于自身，没有 Resident 自有引用或额外使用绑定，目录依赖完整就绪。该 Workspace 不得仍拥有其他目录产物或被其他目录依赖其身份。待提交身份依赖由 Society 与 Creation owner 在同一事务中核对，包括物理目录树外的依赖，结果为依赖、独立或未知；只有独立可以继续。原登记位置及当前解析位置与占位同址、被占位覆盖，或路径别名及证据无法确认时仍拒绝。严格子目录中的占位仅在权威 owner 完整证明不依赖目标 Workspace 身份时原样保留，不因物理包含关系取消、解锁或转交该操作；未知写入方及旧记录缺材料不得视为独立。关系来自当前领域权威登记，不以搜索结果、目录为空或已提交绑定为零替代；任何不满足项均在提交前失败。

Creation 在发布目标和 staging 占位前，同事务保存完整 Workspace 身份依赖声明，独立于原请求 payload。声明必须含规范、排序且去重的 workspace_ids 数组；缺少该字段、结构非法或 NULL 均不能证明独立。version 只是自述标签，不参与读取或重试判定，也不因此改写原声明。重试核对同一依赖集合，不能增加或减少身份；实际绑定仍须在原事务核验活态与现有绑定栅栏。旧缺失声明保留未知，不伪造历史回填。登记、Fork 和 Handoff 生产者冻结显式、继承及来源依赖，并在提交时核对实际使用；默认绑定须冻结，或由 owner 在原事务按固定归属与路径证明不会依赖待退役的自有 Workspace。新占位与退役共享目录锁，实际绑定落表前仍须确认 Workspace 活跃，外键存在不等于未删除。完整声明仅用于依赖证明，不授予资源权限；未知仍阻止父登记退役。

Workspace 的未完成创建不能沿空依赖声明恢复：现行 Workspace 请求必须提交完整依赖声明；未知依赖记录拒绝恢复，不回填历史。已完成旧 Workspace 的同请求幂等读取保留原身份、payload、声明和文件。对仍保留旧请求恢复的 Resident 等其他 owner，旧请求的正常恢复与父登记退役判断分开：只有原操作键、真实发起人、资源身份、生命周期和原请求内容精确匹配，且原操作尚未终态时，owner 才可沿原 NULL 声明恢复；源 Workspace 与最终实际绑定仍在原锁内核验活跃，声明不回填。旧库补列仅由正常 owner 初始化执行；只读依赖检查不建表、不补列，缺少证明仍返回未知。

独立资源与父目录的物理包含关系不构成父身份的拥有关系。历史同址或嵌套登记拥有独立归属时，保留模式只退休目标 Workspace；子资源登记、使用绑定、目录归属、文件及符号链接全部保持，不级联移除、不转移归属，也不解除他人绑定。真正依赖目标身份的目录产物须先由其 owner 处理，不能凭路径独立推定可退休。

成功在同一事务中退休这一身份、撤销其权限资源登记，保存调用者、时间、原位置、当前解析位置及保留文件决定；清理范围和文件清理任务均为空。不排入该资源的讨论投影自动回收，避免讨论 Resident 删除间接清理其工作目录；现有讨论与关联历史保留，保留历史不授予已注销资源的访问权。审计明确记录未退休子登记及保留独立登记、讨论投影的决定，不以零退休子项数冒充不存在嵌套登记。

不会删除、移动或改写目录、符号链接及链接目标，后来恢复原路径也不会补排删除。保留文件不意味着保留旧 Workspace 访问能力：已注销身份不能打开、绑定或复活。仍使用旧文件地址的现行入口须迁移到已核验的独立子资源读口；历史引用保留原文并明确失效，不建立指向新身份的隐式别名。提交前失败整体回滚；提交后的索引确认及同请求幂等重放沿原通用合同，索引未确认不得冒称注销回滚。
