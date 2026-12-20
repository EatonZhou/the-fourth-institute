---
kb_id: decision_528bf9985705
type: decision
project: AI员工
created_at: '2026-09-01'
version:
  number: 44
  created_at: "2026-09-01"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T19:21:31Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/projection.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/resources.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/detail.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/reviews.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/reading_jobs.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/figure_jobs.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/templates/paper.html
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/resource_views.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/paper/test_paper_registration_authors.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/serve_management_portal.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/paper/test_paper_store_index.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/paper/test_paper_library_search.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/paper/test_paper_registration_upload.py
  related:
  - decision_1a2730dcd3d1
  - decision_e37f240e186d
  - decision_f67ae5e70793
  - decision_eb066fbea4ed
  - decision_f560803947c6
  - decision_b6e74d78f7b6
  - decision_6ad0384e020d
  - decision_61e50306cc79
  - decision_3ece26686464
  - decision_4aa13bc21e8e
  supersedes: []
  derived_from: []
---
# Paper 资源、Library 与基础文件生命周期

登录用户从 `/paper` 进入 Portal 的论文工作区。Paper 是 Portal 中一篇有稳定身份的逻辑论文；Research Chat 是页面右侧围绕当前论文或论文集合展开的聊天区。页面把论文发现、登记、阅读、研究产物和聊天协作放在同一处，使用户可以从一组论文缩小到一篇论文，再围绕它阅读和协作。本文负责 Paper 的稳定身份、Library 查询、页面主要区域、登记与去重、PDF 和整个资源的基础生命周期。

生成 Review、Deep Read、Experiment、图表解释、语义搜索和 Collector 都会在这个页面出现，但它们有独立运行状态。`decision_e37f240e186d` 负责这些后台任务怎样排队、产生长期产物和恢复；本文只说明页面怎样进入它们，以及终态产物怎样归入 Paper。

## 先认识页面

### 三个主要区域

| 可见区域 | 位置与内容 | 用户目的 |
|---|---|---|
| Paper Library | 左侧栏；顶部有折叠、刷新和加号登记图标，下方可在 `Library` 与中国计算机学会（CCF）的 A/B 目录两个入口之间切换 | 查找本地 Paper，浏览 CCF 目录，登记论文，启动语义搜索或 Collector。 |
| Paper Research Workspace | 中间主区域；顶部显示当前 Paper 身份、摘要详情和模式按钮 | 在 `Library`、`Today`、`Reader`、`Review`、`Exp`、`Figure`、`Notes`、`Refs` 模式之间切换，处理当前论文。 |
| Research Chat | 右侧协作区，可独立折叠 | 把当前 Paper、当前 Library 集合或明确选择的文本作为受控上下文加入聊天。 |

左栏的向左图标只折叠 Library，右侧 Chat 的向右图标只折叠 Chat。刷新图标重新读取当前 Library，加号图标打开 Paper 登记窗口。折叠不改变 Paper 数据。

### 列表、筛选和详情对象

- **Paper 卡片或列表项** 是一篇已登记论文的摘要，保留稳定 Paper ID，并显示标题、作者、年份、出版地点、标签、关联 Project 和可用研究状态。
- **Library 搜索框** 匹配标题、标签、analysis 和稳定 ID。`analysis` 指对论文生成并长期保存的深度分析文本。
- **筛选控件** 包括年份、出版地点、标签、关联 Project 和文件夹树。它们共同限定当前集合，不修改 manifest。
- **语义检索** 根据自然语言在当前用户可见的 Paper 中排序，运行记录归后台协议。
- **Collector** 根据研究方向或查询收集并登记论文，任务列表显示进度、所有者和结果，运行归后台协议。用户提交前可以把单次最多收集数量设为 1–50；页面与后端共同限制该范围，实际找到数量与新登记数量分别显示。
- **Research Workspace 模式** 是中间区域的八个按钮。模式切换只改变当前工作内容，稳定 Paper 身份保持不变。
- **Reader** 在页内并排展示 Analysis 和 PDF 预览，各面板可折叠并保留阅读位置。PDF 面板提供“全屏阅读”，进入覆盖浏览器内容区的独立阅读界面。React 阅读组件和高亮操作只在全屏界面加载和使用。
- **文本选择菜单** 出现在 Reader 的选区旁。`Add to Chat` 把文字加入聊天草稿；`Translate` 翻译；`Find Ref` 查找引用；`Regist Ref` 登记引用；`Explain` 解释选区。Add to Chat 不自动发送。
- **登记窗口** 是上传 PDF、观察提取进度和修正元数据的表单。它在正式 Paper 创建前使用临时登记草稿。

## Paper 的核心概念

- **Paper** 是 Portal 中一篇逻辑论文，正式身份为 `paper_*`。标题、PDF 文件名或存储路径变化不会产生新身份。
- **Manifest** 是 Paper 的当前业务清单文件，新建写出的格式为 `tfi.paper`，读取只接受该精确格式，不接受其他名称或版本，也不因读取重写历史清单，文件名是 `manifest.json`。它保存身份相关元数据和当前状态。
- **Bundle** 是 Paper 专属的文件目录。它把 PDF、派生文本和长期研究产物限定在同一个资源边界内。
- **Library** 是全部已登记 Paper 的查询视图。它由 manifest 和可重建索引构成，不拥有论文文件事实。
- **索引** 是从 manifest 汇总出的快速查询副本。索引损坏或过期时可以从 bundle 重建。
- **Fingerprint** 是去重键。Portal 依次使用去版本 arXiv ID、DOI、OpenAlex ID 和规范化标题 fingerprint 判断两次登记是否指向同一论文。
- **Asset** 是 bundle 中通过受控入口读取的文件，例如 PDF、图表或生成图片。Asset resolver 只允许解析已登记 bundle 内的路径。
- **Registration draft**，页面称登记草稿，是用户上传 PDF 后产生的临时、私有解析记录。`upload_id` 是它的定位键。
- **CCF A/B 目录** 是中国计算机学会按类别、等级和出版批次组织的会议或期刊论文目录。目录条目在登记前还没有本地 Paper ID。
- **PDF** 是 Portable Document Format 格式的论文文件。Portal 可以在 Paper 没有 PDF 时先保留身份，也可以在以后补传或替换文件。
- **外部论文标识符** 用于跨来源识别同一论文：arXiv ID 标识预印本，DOI 是数字对象标识符，OpenAlex ID 标识 OpenAlex 书目记录。
- **Contributor** 是可以修改 Paper 的用户权限；**viewer** 是可以读取 Paper 和 asset 的权限。这些用户权限与后台 worker 的内部文件权限分开判断。

Manifest 当前记录标题、作者、年份、venue（出版地点）、摘要、外部 identifiers（标识符）、去重 fingerprints、来源、文件、关系、标签和业务状态。Bundle 按职责保存 `text` 派生文本、`reviews` 长期 Review、`notes` 笔记、`refs` 引用、`figures` 图表和 `runs` 运行材料。

## Paper 页面背后的 Lineage

### 一个页面对应一个 Lineage

Paper 页面的 AI 工作都由一个普通 Lineage 完成，本文称它为 **Paper Lineage**。页面的绑定记录保存这个 Lineage 的 ID。Portal 不按用户、论文、后台任务或聊天再建其他 Paper Lineage，Lineage 本身也没有任何 Paper 专用的字段或类型。

已登录的 User 都能打开和使用同一个 Paper 页面；Resident 调用页面接口时必须说明所在的 Lineage，并且仍是它的成员（`page_api_auth.authorize`）。页面筛选、布局和未提交的草稿仍然按用户各自保存。能使用页面，不会扩大用户对各篇 Paper、Project 和外部资源原有的读写权限，这些读写由权限系统判定（decision_b820faf42218）。

用户既可以在 Paper 页面使用功能，也可以直接打开这个 Lineage 查看其中的 Resident、对话和运行情况；两处看到的是同一批 Resident 和同一份对话。

### 三类 Resident 的归属

| 类型 | 属于哪里、怎样共享 | 页面怎样使用 |
| --- | --- | --- |
| 语义搜索 Resident | Portal 范围职责 `search.paper` 登记的 Resident，由各页面共用，不属于 Paper Lineage | 页面通过共享的语义搜索提交当前用户、查询和按权限选出的候选论文，规则见 decision_eb066fbea4ed 与 decision_1a2730dcd3d1 |
| 九个固定功能角色 | 属于 Paper Lineage，所有用户共用，不按用户、论文或任务复制；角色键和产物职责统一见 decision_e37f240e186d 的“固定功能对应表” | 页面按钮触发 Lineage 中对应的事件，由 Effect 把本次任务投递给对应 Resident；功能对应表与结果协议见 decision_e37f240e186d |
| Research Chat Resident | 新研究槽属于当前用户已有的个人 AMA；旧会话保留原身份并显式转换关联 | 用户选择持续 Resident，切论文更新材料索引，全屏沿用同一选择 |

语义搜索 Resident 所在的 Lineage 是 Portal 的公共搜索服务，不是第二个 Paper Lineage；使用搜索也不带来对那个 Lineage 的管理权限。

### Research Chat 的身份与可见性

Research Chat 的目标由当前用户范围关联持有。新建持续研究槽使用 `paper.research.slots`，用户显式新建后在其已存在的个人 AMA 中创建普通 Resident；缺 AMA、归属不符或权限不足明确失败，绝不回退公共 Paper Lineage。浏览、刷新、读取目录和挂载空会话不创建或迁移身份，也不调用模型。每个 Resident 保留自己的 owned Workspace 与 cwd，材料索引引用用户 AMA 的受控目录；文件与会话权限继续由现有 owner 核验。

旧会话保留原 `surface-chat:<用户>:paper:<workspace_key>`、Resident、会话、workspace_key 和 owned Workspace。未转换的共享声明只作为只读迁移来源，查询限于当前用户的 scope；重复 scope、来源缺失、归属失配和关联冲突明确失败。已导出的 `paper.conversations` 是该 scope 的唯一解析权威；残留声明必须与导出回执一致，不能自动选择其中一个。每次查询重新以当前 actor 读取 Resident，撤销授权立即阻止后续访问，导出记录不授予永久可见性。目录仅隐藏明确 forbidden 项并保留引用；不存在和服务不可用分别处理，不笼统吞掉 403/404。

### 持续研究 Chat、材料索引与用户 cwd

每用户可维护一个或多个持续研究 Resident，显式新建、选择或重试。全屏沿用所选身份；切换论文只更新授权材料索引，不切换 Resident、不清空历史或重发初始化。材料索引保存 Paper ID、附件和不可变版本；每次材料读取重新鉴权，移出材料不擦除已存在的会话。Chat/Resident owner 拥有消息、执行和取消，Paper owner 只负责目标关联及材料，正式单篇深读继续使用共享 Deep Read。

### 旧关联的受控转换

转换关联与 MoveLineageObjects 是独立操作。前者不移动 Resident、改 cwd、解绑 Workspace、复制历史或调用模型；后者须由相应持权方通过正式 Society 迁移流程执行，完成后核对原身份、owned Workspace 和会话。

1. 原会话所有者以本人 User 身份 POST `/api/workbenches/personal-conversations/export`，提交 `{scope, expected_resident_id}`。服务核对 scope 用户、Resident created_by、当前读取权限及唯一 owned Workspace；缺来源或冲突拒绝。成功保存 exported 用户关联，保留原标识并移除旧 Invocation 同 scope 缓存。重复请求核对相同身份后返回同一关联，不新建身份。
2. Workbench 编辑者以自己的身份 POST `/api/workbenches/personal-conversations/detach`，提交 `{workbench_id, scope, expected_resident_id}`。服务核对当前 Workbench 写权及所有者导出回执，只删除完全匹配的旧声明；空的非 main 个人 alias 一并移除。其他共享角色仍完整校验，失效则拒绝发布，不需要读取他人 AMA。
3. 保存成功而发布失败时保留 exported 关联；重入只发布精确的 detach 差异，有其他草稿则拒绝。发布成功后状态为 detached，回执丢失可幂等重入。剩余旧声明为有限迁移库存，不能增加或改写；全部 detached 后该工作台的旧来源读取自然结束。

仅代码发布不执行上述数据转换。没有用户授权时，保留共享旧声明与原会话；须由 各所有者完成第一步，再由持权编辑者完成第二步。其他 Resident 的管理和私人 AMA 授权仍按各自正式操作核验。

### 绑定与删除

九个固定功能角色属于共享 Paper Lineage，共享 Workbench 保存、发布、启用与诊断只依赖这些共享角色和事件。个人声明不作为共享角色或公共调用资格，不要求合法编辑者持有其他用户 AMA 的读取权限。共享角色失效仍拒绝发布；个人关联失效只影响其相应会话。

删除页面或论文不删除已经产生的个人研究会话。个人关联解析失败不创建替代 Resident、不选择其他用户会话、不重新投递输入。Google／DeepSeek 翻译仍是独立服务，不因个人 Chat 新增共享翻译角色。

## 用户完成工作的路径

### 搜索、筛选、打开和导出

1. 用户打开 `/paper` 时，页面确认登录身份并显示当前站点、当前账号的本地目录。首次使用分批建立基线，再补上期间的变更。之后，浏览器按游标收取新增、修改或移除的论文以及评审和个人收藏变更，按 ID 更新本地目录，并在同一事务保存进度。权限变化时服务端重新检查受影响论文的可见性。整个可见范围变化时分批建立新基线。
2. 用户输入文本，并按年份、venue、标签、Project 或 folder tree 组合筛选。文本相关性按标题优先、精确标签高于摘要的顺序计算，作者、摘要和其他元数据参加后续匹配。
3. 页面先显示前 100 条结果，每次“加载更多”再追加 100 条；用户也可以把当前筛选后的列表导出为 Markdown。
4. 用户选择 Paper。中间区域按需请求 manifest 和指定长期产物，PDF 通过单独受控 URL 加载，不嵌入详情 JSON。
5. 页面先取得当前用户身份，再恢复该用户保存的筛选条件、所选论文和阅读模式。有明确 Paper ID 的直达链接或恢复视图并行读取 Library 与论文详情；目录请求缓慢或失败时，论文仍独立打开，目录区域保留错误与重试入口。PDF 在基础详情就绪后开始加载，分析面板独立等待摘要和分析内容。恢复后的详情读取不自动启动 AI 研究任务。

目录响应到达时保留当前已打开的论文视图，避免再次创建阅读面板。页内与全屏切换保留同一 Reader 文档与批注；布局跟随仍响应容器移动和尺寸变化，但仅在属性或矩形变化时写入 DOM。离开 Reader 模式后保留的隐藏实例不测量文档矩形，也不逐帧重写 hidden、inert 或样式。批注保存与退出失败时保留文档的规则继续有效。

Library 响应还提供 folder tree、可用筛选词表和研究工作流摘要，页面用这些辅助数据组织当前集合。

- **Library 包含当前用户可见的全部 Paper。** 服务端按页读取统一资源索引中的 Paper 记录，单次查询的 5,000 条上限不会截断列表；筛选、排序和收藏过滤都在这份完整集合上进行。 查询使用资源类型 `paper` 限定候选；`paper` 分类标签也用于 Review，不能用于决定 Library 中的论文身份。Review 继续通过所属 Paper 的研究产物入口展示，不单独计作论文。
- **文件夹树按 venue → 年份 → session 三层组织。** venue 和年份默认展开，session 默认折叠；用户点击节点切换展开状态，状态只保留在当前页面。展开的 session 列出其中的论文，可直接打开。
- **视口外的 venue 节点不参与首次布局。** 文件夹树可能有上万行，页面让滚动区域外的 venue 节点跳过布局与绘制，接近视口时再排版；显示内容和交互不受影响。

### 上传 PDF 并登记 Paper

1. 用户点击加号，上传一个不超过 512 MiB（536870912 字节） 且通过 PDF 内容验证的文件。
2. 后端创建只属于当前用户的登记草稿，以 `upload_id` 返回。状态使用 `queued`、`done` 或 `error`，并包含当前步骤、可编辑元数据和提取错误。
3. 提取器优先读取 PDF 中明确的 arXiv ID，缺失时再从文件名识别。正文标题优先于 arXiv 页眉噪声；模型补充不会覆盖已经识别的 identifier。作者列表只有读起来像署名时才保留：PDF 属性、正文首页和模型返回的作者逐项检查是否像人名（首字母大写的词、缩写首字母、姓氏前缀、2–8 字的中文姓名，脚注标记会去掉），不足八成像人名的列表整体丢弃，留空由用户填写，避免把正文句子登记为作者。
4. 用户检查并修正元数据，然后选择一个或多个关联 Project。登记也可以直接引用本地 PDF、本地 analysis 或 PDF URL；请求必须提供最小元数据和至少一种可用来源。
5. 后端逐个检查关联 Project 的 contributor 权限。受 Project scope 限制的用户至少要关联一个允许的 Project，否则返回 403。
6. PaperStore 在锁内按 arXiv、DOI、OpenAlex、标题 fingerprint 的顺序去重。索引过期时先从 manifest 重建，再进行比较。
7. 命中现有论文时返回原 Paper ID，并合并允许补充的元数据、来源、标签或关系。全部 fingerprint 都未命中时才分配新 `paper_*` ID。命中现有论文且没有带来新 PDF 时只合并，不重新启动摘要与资产任务；每日论文搜集用这一点把已有论文关联到新的 Project。
   每次写入 manifest 时，`relations.projects` 只保留项目登记中存在的 Project ID；`project_ids`、`session` 或已有关联里的其他名称不会成为项目关联。Project 改名或删除时由 `RenameProject`、`DeleteProject` 同步改写或去掉关联（`decision_4648f7fa3295`）。
8. 登记成功会消费草稿中的上传 PDF。草稿过期后不能继续登记，同一临时文件不会重复消费。

PDF 入库统一检查内容是否以 `%PDF` 文件头开始，上传、直接本地登记和远端下载使用相同判据，不以扩展名或 HTTP Content-Type 代替内容检查；这项检查用于拒绝 HTML、空文件等明显错误内容，不保证整个 PDF 可解析。本地来源在分配 Paper 身份和创建目录前完成预检，复制后的文件还须通过同一检查才可发布为 `paper.pdf`。普通 `analysis.md` 来源保持文本入库规则。远端下载的空响应、非 PDF 内容或网络错误按下载失败处理：保留 Paper 身份及原始 URL，默认登记状态记为 `pdf-missing`，在 `source.pdf_download_error` 保存重试次数和原始错误，不留下无效的 `paper.pdf`；后续补传与 Creation 回执的身份连续性保持不变。

参数错误返回 400，Project 权限失败返回 403，文件超过 512 MiB（536870912 字节） 返回 413。下载或解析失败保留在草稿或登记结果中，用户可以修正元数据、改用其他来源或重新上传。

### 从 CCF 目录登记

1. 用户在左栏切到 `CCF A/B`，按 venue、年份或 issue 展开目录，也可以搜索 venue 或年份。
2. 列表标明目录条目是否已有本地 Paper。显式刷新会更新目录缓存。
3. 用户登记条目时，后端按相同身份规则复用或创建 Paper，并保留已有 `related_projects`。
4. 元数据和网页补全属于 CCF enrichment 后台任务。目录只显示它的投影；状态、缓存和错误由 `decision_e37f240e186d` 负责。

### 阅读并把上下文交给 Research Chat

1. 用户选择一篇 Paper 后进入 Reader。页内展示 Analysis 与 PDF 预览，各自保留滚动位置。点击 PDF 面板的“全屏阅读”进入完整阅读界面，退出或按 Esc 返回页内预览并恢复当前 PDF 阅读位置。
2. 用户选择文本并执行菜单动作。Add to Chat 只填入草稿，由用户决定何时发送。
3. 选中 Paper 时，页面向规范 Chat Workspace route 发送受控单篇上下文：Paper ID、标题、作者、venue、年份、bundle root、可用文件路径、摘要和 analysis 摘录。
4. 未选中 Paper 时，页面发送当前 Library collection：模式、查询和筛选，以及数量受控的候选 Paper。
5. CCF 等尚未登记的目录条目只有在用户显式附加时进入 Chat；它们不会因此获得本地 Paper 身份。

Paper 页面按本文用户研究槽或保留的旧会话 scope 解析 Research Chat Resident，Chat Workspace/Resident 协议拥有消息、会话和执行生命周期。Add to Chat 保留草稿语义；Explain、Find Ref、Regist Ref 等交互按各自业务入口处理，引用登记仍由业务 owner 校验保存。选区 Translate 的现行 Google／DeepSeek 独立服务路径与聊天分离，不再将所有翻译写成复用 Chat，也不新增共享翻译 Resident。

翻译可称第十项业务能力，九个共享研究角色仍维持原清单。已授权待上线方案仅发送翻译指令、原文、源／目标语言、显式术语和格式要求，默认只返回译文；去除 Portal 通用 system、身份、协作、历史、工作区及工具目录。通过正式 Model API／Chat adapter 和统一 prompt owner 构造，不在 Paper 直读密钥。专用 MT 若只支持单 user，则按正式参数传语言与术语，不额外添加 system。

Dev 已交付 material_task_instructions 和配方 v2，最终 wire 替身验证通过，尚未发布、加载。新配方进入账号私有缓存键，已受理 v1 继续原配方恢复，Google 协议不变；缓存命中或 Preview 不作为生产送达证明。保留鉴权、文档版本、取消、执行绑定及真实 provider/model 记录。Kimi 订阅 verified 翻译实验已永久取消；旧创建/翻译入口明确拒绝，既有绑定仅供只读检查。缓存不再创建或查询实验专用结果表，不接受内部 verified 准备及复用证明接口；历史 verified 任务仍禁止成功发布，授权且租约有效的失败记录可完成。普通 Model API 翻译与该实验分别管理，供应商上线状态以实际发布回执为准。

### 全屏阅读与个人批注

全屏入口使用固定提交 04795bfbafd55600e042d62e05f9a4147458ae53 的 Zotero Reader，维护独立可重现保存契约补丁；仅全屏启用，页内预览继续使用 PDF.js。宿主在实际页面渲染后确认近期阅读，同次嵌入式与全屏共享确认身份，退出后重新打开形成新的阅读确认。React 宿主关闭前先提交焦点编辑再等待公开 flushAnnotations，失败保留修改和交互，不销毁文档。

附件由已登记 Paper manifest 定向解析；显式 POST open 才按需导入单篇不可变版本，保留原 PDF 与历史版本，不扫描迁移全库。个人批注绑定认证账号、Paper、附件 ID 和不可变版本；服务端使用 revision CAS 与同正文 operation_id 回执重放，替换与批注提交共用权威锁，替换后拒绝旧版本写入。所有请求核验 expected principal，POST 同源校验；客户端不能指定文件路径或其他账号。旧 PDF.js 高亮与阅读位置不自动迁移，不宣称跨引擎恢复。

Paper 注销通过 Reader 删除意图协调，注销事实不明不清理，活跃对象失败后可解除遗留冻结；既有目录维护恢复有界意图，bundle 队列唯一负责物理删除。无 Reader 数据的普通 Paper 删除不建 Reader 表或目录。全屏 API 为 POST /paper/api/reader/open、GET/POST /paper/api/reader/annotations、GET /paper/api/reader/pdf，构建资源由 protected /paper/reader-assets/ 提供。回退旧全屏构建时保留批注回执和附件版本，不自动回收。

全屏阅读器的 `POST /paper/api/reader/open` 可用 `Prefer: return=minimal` 取得当前认证账号与固定的 Paper、附件 ID 和不可变版本。宿主并行读取该版本的个人批注与第一段 PDF，批注初始状态就绪后才开放编辑。PDF.js 通过 `GET /paper/api/reader/pdf` 按页面需要取段，服务端对有效范围返回 `206` 和 `Content-Range`，越界返回 `416`。兼容服务若对首段请求返回完整 `200`，宿主以该响应作为完整文档打开。

每个 PDF 请求独立验证当前认证账号、expected principal、Paper 访问权和附件版本，响应使用 `private, no-store`。同次阅读的所有分段都绑定打开时的版本。替换附件后，仍有权限的用户可读取已保留的旧版本；权限撤销、版本不可用或后续分段与打开时的长度和范围不一致时，读取返回失败。批注继续绑定该账号与文档版本，替换后旧版本写入被拒绝，关闭仍需等待批注保存成功。

### 历史 PDF.js 全屏接口（保留数据，不再作为默认宿主）

全屏阅读覆盖浏览器内容区，默认按可用宽度显示 PDF。React 仅承担全屏外壳，通过同源 iframe 加载固定版本的 Mozilla PDF.js 完整 Viewer。文字选择附近的高亮按钮、点击高亮后的颜色与删除工具、撤销、搜索及缩放复用 Viewer 原生交互。页内 PDF 保持公共预览器，不加载 React 或高亮工具。关闭全屏前保存修改，退出后恢复页内阅读位置并释放渲染和订阅。

高亮是当前认证账号的个人阅读状态，按账号、稳定 Paper ID、PDF fingerprint 和高亮 UUID 保存于共享 presentation 存储。记录保留原文及各页归一化矩形，可附带经过校验的 PDF.js 原生高亮几何数据，以恢复颜色、旋转及手绘。旧矩形记录打开时转换成可编辑标记，但不写回；只有实际修改才升级保存格式。缩放、窗口变化或刷新后按页内坐标恢复；不同 PDF fingerprint 不混用标记。无文字层的扫描 PDF 可以阅读和手绘，文字高亮需要文本层。

读取、新增和删除高亮都校验当前 Paper viewer 权限；身份来自认证上下文，不能通过请求指定其他账号。只读论文用户可以保存自己的高亮，高亮不修改原 PDF 或资源权限。逐条幂等写入避免覆盖其他高亮。个人状态载入前禁止编辑。原生编辑立即显示，界面区分待保存与已同步；保存失败保留当前修改并提供重试，退出保存失败则留在阅读器，不把失败显示为成功。删除账号时清理其个人高亮。

Viewer 绑定当前 Paper，不允许通过本地打开或拖放替换文档。Portal 个人存储只接收高亮，未接入个人存储的批注、签名、图片等编辑入口隐藏。PDF 原文件内嵌注释与个人高亮分开管理。

`GET /paper/api/highlights?id=&document=` 返回当前账号对指定 Paper 和 PDF fingerprint 的高亮。
`POST /paper/api/highlights` 使用 `paper_id`、`document` 和 `operation`：
新增或更新为 `add`，携带 `highlight:{id,text,rects:[{page,x,y,width,height}],native?:[...]}`；
删除为 `delete`，携带高亮 `id`。页码从 1 开始，矩形按页宽高归一化到 0–1。可选 `native` 仅接受高亮类型、对应页码、有限数字坐标、颜色、透明度、厚度及有大小上限的文字四边形或手绘点，不存储任意动作或脚本。

### 替换 PDF、只删 PDF 或删除 Paper

- Paper contributor 可以补传或替换当前 PDF。成功后更新 manifest 的当前文件并刷新派生文本状态，Paper ID 和其他长期产物不变。
- Paper contributor 可以只删除 PDF。后端同时删除派生文本 cache，并把 Paper 标为缺少 PDF；manifest、Reviews、Notes、Refs 和 Figures 保留。
- 远程 PDF 获取失败不会删除 Paper 身份。Contributor 可以稍后补传文件。
- Paper 包的目录删除与保留按《目录与路径协议》（decision_4aa13bc21e8e）处理，资源索引仍由 Paper 领域通知。
- 读取不存在的 Paper 或 asset 返回 404。后端不会用相似论文或其他文件替代目标。

## 个人收藏

### 自建档案与协作

默认收藏与近期阅读只属于当前主体。自建档案按所属用户和档案名称区分，目录与论文指针保存在该档案内。移动或移除指针只改变档案中的组织方式，论文及其访问权限保持不变。

页面和已选用 Paper 工具的 Resident 通过 `builtin:paper` 操作档案。`ListPaperArchives` 列出档案，`CreatePaperArchive` 创建档案，`GetPaperArchiveTree` 读取目录和可见论文的位置，`CreatePaperArchiveFolder` 创建子目录，`PlacePaperInArchive` 添加或移动指针，`SetPaperFavorite` 设置收藏状态。省略 `owner` 时操作调用者自己的空间。

Resident 指定其他用户为 `owner` 时，只能协作维护该用户的自建档案。管理员通过 `resident-archive-collaboration` 控制是否提供此功能（decision_4527448ad07f）。开关默认关闭。每次操作都要求权限系统已启用，且该 Resident 对目标用户拥有管理权限。读取和修改论文指针还按 Resident 自己的身份核对论文可见性。关闭协作保留已有档案和指针。

### 个人清单

收藏帮助用户从可访问的论文库中保留自己的阅读清单。收藏的身份是已认证用户与稳定 Paper ID 的组合，个人状态由 Paper 收藏领域维护，使用 Portal 共享状态数据库持久化；刷新、更换浏览器或 Dev/Release 切换后仍可读取。收藏不属于 manifest、标签或共享论文产物，不修改 Paper 的 ACL，也不授予访问权限。账号个人数据清理同时删除其收藏。

列表、左侧目录和论文详情提供同一收藏开关。点击后保存明确的收藏布尔状态，重复请求保持幂等；同一页面的各入口同步显示，等待保存期间禁用该论文的重复操作，失败保留原状态并显示错误。收藏不会切换当前论文或重新加载阅读内容。

新增收藏必须验证调用者对目标 Paper 的当前读取权限；只读用户也能维护自己的收藏，无须论文 contributor 权限。身份仅从服务端认证上下文取得，忽略请求自报用户。取消收藏只操作调用者的个人记录，因此论文被删除或权限收回后仍可清理自己的失效收藏。

“只看收藏”与文本、年份、venue、tag、project、Today、Collector 和语义搜索结果共同过滤；它与当前可见论文取交集，保留原有相关性分数和顺序，不为收藏额外提升排名。Library 返回当前用户的 `favorite_ids` 供各入口显示；失效收藏 ID 可以保留，但不会使不可见论文的元数据进入结果。并发收藏写入由持久状态事务串行化，避免覆盖其他论文或其他用户的更新。

近期阅读和收藏列表按有限批次读取当前用户可见的论文索引。查询按索引记录的 JSONB 字段筛选和排序。一次索引查询内的多批读取使用数据库统一的只读快照边界；事务隔离级别在任何查询执行前设置，兼容独立连接池与按 schema 共享的连接池。分页和个人记录不会绕过论文的当前访问检查。

## 设计点

- **稳定身份贯穿所有入口。** Library、CCF 登记、详情、Research Chat 和后台任务都继续引用同一 Paper ID。
- **Manifest 拥有当前业务元数据。** Bundle 拥有文件事实；可重建索引只加速查询和去重。
- **Asset 读取不能逃出 bundle。** 绝对路径、父目录逃逸或未登记目标会被拒绝。
- **查询只覆盖当前用户可见的 Paper。** 筛选和排序不会改变 ACL，也不会产生第二份身份。
- **去重与合并在锁内完成。** Manifest、fingerprint 表和索引保持一致。
- **基础资源生命周期与后台运行分开。** 活动 job 不写入 manifest；只有成功形成的长期业务结果才进入 bundle 或更新当前状态。

## 组件怎样协作

| 组件 | 负责什么 | 故障后的处理 |
|---|---|---|
| Paper 页面 | 三栏布局、查询条件、当前 Paper、模式切换和可见反馈 | 重新打开时复用本人目录缓存并静默更新，单篇详情按需读取 |
| PaperStore | 登记、稳定身份、manifest、去重 fingerprint 和 bundle 生命周期 | 在锁内重建过期索引后继续去重 |
| 统一资源索引的 Paper 记录 | Library 的可见集合、筛选输入和语义搜索候选；每次查询按当前用户鉴权 | ResourceService 从全部 manifest 重新投影 |
| PaperStore 索引 | 本地登记匹配与 fingerprint 去重 | 从全部 manifest 重建 |
| Asset resolver | 在 viewer 权限和 bundle 边界内返回文件 | 缺失返回 404，越界拒绝 |
| Registration draft store | 保存当前用户上传、提取状态和可编辑元数据 | 错误留在草稿；过期后要求新建草稿 |
| Research Workspace | 按需请求 Review、Exp、Figure、Notes 和 Refs 等产物 | 各后台动作按自己的协议恢复 |
| Chat Workspace route | 消费 Paper 领域已解析并鉴权的 Resident 目标，读写其规范会话 | 由 Chat/Resident 协议恢复，不重复创建成员或发送初始化输入 |

```text
PDF 或外部来源 → 私有登记草稿 → 权限检查 → fingerprint 去重
                                   ↓
                      复用现有 Paper 或创建 paper_*
                                   ↓
                         manifest + bundle
                                   ↓
                     可重建索引 → Library → Research Workspace
```

这种结构让同一论文从不同来源登记时仍保持唯一身份；索引可以重建，长期文件不会依赖查询缓存；后台任务也可以围绕稳定 Paper ID 独立演进。

Paper 目录缓存按当前登录者隔离。目录根据已提交的索引变化和权限变化增量更新，读取端按当前策略复核每条论文。关键词预览可即时使用本地目录，正式结果仍由服务端返回。服务端按索引中的正文和元数据匹配，复用原有排序和授权边界。

Research Workspace 按论文与正式产物类型查询内容。通过 Lineage 功能流程或授权工具提交的有效产物，与页面按钮产生的产物使用同一发现和显示规则；无需本页面先启动一个 job。页面依据领域变更重新查询，并在重新打开或刷新时重建内容。正式产物的关联、提交和入口无关更新由 `decision_e37f240e186d` 定义。

`review_*` 的注销由 Paper 领域接管，通过 `UnregisterResource` 调用已有 Review 删除流程，释放关联工作、数据库记录及评审文档。Paper 已级联删除的 Review 再次注销可以成功；权限拒绝、工作尚未释放或记录仍存在时保留失败，不能报告清理完成。

### PDF 资产任务中断与显式重试

上传或替换 PDF 后，非 AI 资产任务提取 `text/pdf.raw.txt`、参考文献与图表。它不产生 `text/pdf.clean.txt`，不启动摘要或深读；clean 仍由对应研究流程按需生成。资产任务与每次执行尝试保存在 Paper 的 runs 中，记录任务 ID、原排队时间、执行进程身份、attempt 和当前调用者。

详情读取只观察状态：执行进程已确认退出的 queued/running 显示为 interrupted；历史任务缺少可恢复的执行身份且本进程无活跃线程时，也显示 interrupted。未知或仍存活的进程不因排队时间长而被判死。查询不启动提取，不借用历史 actor 的身份。新任务按创建次序选取，旧任务迟到完成不替代当前 PDF 的任务。

Contributor 使用 `POST /paper/api/papers/assets/retry`，提交详情中的 `{paper_id, job_id}`，以当前认证调用者重试同一个持久任务。目标已被新任务替换时返回 400，要求重新读取详情；当前任务活跃或已完成时幂等返回。interrupted/error/skipped 可以显式重试。每篇论文的跨进程接收锁合并并发重试；旧 attempt 或旧 PDF 的待执行任务不继续提取或覆盖新状态。开始实际提取前再次核对当前调用者的 contributor 权限。

重试返回 `{paper_id, assets_job, reused}`，返回 queued 只表示已接收；调用者须继续读取详情确认 done/error/skipped。重试会重新执行 raw/参考文献/图表全流程，已单独提取的参考文献也可能再次提取。上传文件、原 PDF 和线上配置不因重试入口而被替换；任务没有输入 PDF 时明确 skipped。进程重启后采用显式授权重试，不自动重放用户业务。

## HTTP 接口

Paper 页面与 Reader 通过已安装的 `builtin:paper` 工具请求普通 JSON 业务操作。列表、登记、研究对话、阅读位置、批注和翻译均由当前主体调用相应属主；登记键、批注操作 ID 及预期修订继续由原事务校验。PDF 分段、图片、附件和 multipart 上传沿用文件入口。

- **Library 查询：** `GET /paper/api/library` 返回当前用户可见的 Paper 列表、filters、folder tree、workflow metadata 和个人 `favorite_ids`；`favorite=1` 将收藏与其他查询条件取交集。页面使用 `compact=1`：列表项只带显示与筛选所需字段，摘要截到 300 字，folder tree 只含各层名称和数量，session 下的论文由页面从列表分组得到。
- **个人收藏：** `POST /paper/api/favorites` 接受 `{paper_id, favorite: boolean}`，幂等设置当前已认证用户的收藏状态；新增检查读取权限，取消允许清理已不可访问的 Paper。
- **Paper 详情：** `GET /paper/api/papers/detail?id=&sections=` 返回指定 Paper 的 manifest 和所选长期产物；PDF 以受控入口表示，不内嵌字节。
- **创建登记草稿：** `POST /paper/api/papers/registration-draft` 校验 512 MiB（536870912 字节） 上限和 PDF 格式，创建当前用户私有草稿并启动元数据提取。
- **查询登记草稿：** `GET /paper/api/papers/registration-draft?upload_id=` 只向创建者返回状态、步骤、可编辑元数据和错误。
- **正式登记：** `POST /paper/api/papers/register` 校验来源与关联 Project，复用既有 Paper 或创建新 Paper。
- **CCF 登记：** `POST /paper/api/ccf/register` 把目录条目变为正式 Paper，复用或创建身份，并保留已有 `related_projects`。
- **上传或替换 PDF：** `POST /paper/api/papers/upload-pdf` 要求 contributor，保存当前 PDF 并刷新派生文本状态。
- **重试 PDF 资产：** `POST /paper/api/papers/assets/retry` 使用当前 contributor 与 `{paper_id, job_id}` 恢复已中断/失败的非 AI 资产任务；状态与幂等规则见上文。
- **只删除 PDF：** `POST /paper/api/papers/delete-pdf` 要求 contributor，删除 PDF 和派生文本 cache，保留 manifest 与长期研究产物。
- **删除 Paper：** `POST /paper/api/papers/delete` 要求 contributor，目录删除按《目录与路径协议》（decision_4aa13bc21e8e）处理，并通知统一资源索引。
- **读取 asset：** `GET /paper/api/asset?id=&kind=&figure_id=&generated_id=` 校验 Paper viewer 和 bundle 路径后返回受控文件。
- **CCF venue：** `GET /paper/api/ccf/venues` 返回按类别和 rank 组织的 venue 数据。
- **CCF 年份：** `GET /paper/api/ccf/years?venue=` 返回指定 venue 可用的年份或 issue。
- **CCF 论文：** `GET /paper/api/ccf/papers?venue=&year=` 返回指定 venue 与年份或 issue 下的论文，并标记本地登记状态。
- **Paper API 文档：** `GET /paper/api/docs` 返回当前公开 HTTP 契约。

## 引用标题识别

引用正文先做统一换行、断词、编号和空白归一化，再按有顺序的规则表提取标题候选。规则覆盖 DOI 前标题、Open X 规范名、作者后引号标题、结构化作者/年份/venue 模式、typed marker、冒号和句子 fallback；先命中的有效候选结束识别。

所有规则候选必须经过同一个验证器。验证器负责清理 venue、URL、DOI、年份与尾部标点，并拒绝过短文本、纯标识符、作者列表和 venue tail。规则本身不能直接返回最终标题，也不保留另一套分支式识别器；新增格式通过插入具名规则和验证样例扩展。

## 页面 URL 的身份参数

Paper 页面与 Library API 的 URL 身份参数固定为 `paper`、`semantic` 和 `collector`；前后端不接受 `paper_id`、`search`、`semantic_id` 或 `collector_id` 别名。

登记成功并打开论文后，地址栏立即以 `paper` 参数保存返回的 Paper ID，与在 Library 中选择论文使用同一套地址同步规则。刷新页面或复制地址后仍能打开同一篇论文。

## 分析 v0 与短摘要

中文短摘要作为 Reader 分析面板的 v0 阅读内容，在尚无 Analysis 正文时显示“分析 v0 · 短摘要”。存在深读正文时展示该正文。v0 直接读取 summary.md，不复制到 analysis.md、不标记 analysis_ready，也不把短摘要计入完成深读的论文数。顶部详情不重复展示摘要。分析正文隐藏受控生成头部，面板显示简洁来源及 token 用量，技术定位字段按需展开。
