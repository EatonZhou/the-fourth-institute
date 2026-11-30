---
kb_id: decision_8273271b67b1
type: decision
project: AI员工
created_at: '2026-09-02'
version:
  number: 60
  created_at: "2026-09-02"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-30T19:45:15Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 9
metaness: 2
ai_generated: false
links:
  source: []
  related:
  - decision_6febe7bb57f9
  - decision_f2a6a5dd4646
  - decision_c953eab654cd
  - decision_ef80c6d3b5ee
  - decision_06defc47e960
  - insight_ee85097d560b
  - insight_62b384b1e497
  - decision_4aa13bc21e8e
  supersedes: []
  derived_from:
  - thinking_091fdad228c4
---
# Portal Test Case、Catalog 与运行证据协议

Portal 的测试框架（Python 包 `management_portal/test_framework`）把仓库里的自动化测试登记为带说明的测试条目，支持按模块、重要级别和覆盖角度查找、计划、执行与保存证据。开发者、审查者、Agent、ResourceService 和 Test 工作区共用目录及运行记录。当前本地执行只运行 pytest；TAU 声明式条目继续可运行；真实页面验证使用独立的可选 Playwright/Chromium 运行时，。运行由独立执行进程承担，Web 重启不直接中断已有记录。

本 Design 定义测试条目和测试目录、运行计划、运行记录、pytest 本地执行及 TAU 声明式运行，也定义 `/test/api/*` 接口和权限。Test 工作区见 `decision_f2a6a5dd4646`；TAU 的使用任务模型见 `decision_c953eab654cd`；开发者验证范围见 `decision_6febe7bb57f9`。

## 基本概念

- **Test Case（测试条目）**：一项稳定的测试意图，说明验证什么、属于 Portal 哪个功能模块、有多重要、从哪个角度覆盖。它有一个永久 ID，Python 函数改名或移动文件不改变这个 ID。
- **Implementation（实现入口）**：把测试意图连接到可运行的 pytest 函数，或保留的 TAU 任务声明。一个 Test Case 可以有零个或多个 Implementation；没有 Implementation 的条目只登记测试意图。
- **Catalog（测试目录）**：全部 Test Case 的集合。pytest 函数从源码自动发现，标题、说明和分类写在 docstring；TAU、SPEC Design 和设计点 Live 用例保存在各自 JSON。仓库不保存生成目录。
- **runner（执行方式）**：`pytest` 是当前可运行的本地执行方式；`tau` 执行 Resident 真实页面验收；运行前须安装独立 TAU 浏览器运行时并配置 portal-test 状态。`browser-script` 不再注册。
- **profile（运行配置）**：实现声明可以在哪种环境下运行。当前有 `local.fixture`（本地测试数据，风险 `isolated`）、`live.controlled`（在显式选择的实例 Dev 上使用受控测试账号，风险 `live-account`）和 `provider.native-opt-in`（显式的独立 Provider 原生账号验收，风险 `live-account`）。
- **外部 Provider 原生账号验收**使用 `provider.native-opt-in`。默认回归及发布选择均排除该 Profile 的实现，即使请求直接列出 Case ID 或 implementation ID。没有兼容实现时，计划返回 `native-provider-opt-in-required`。只有显式设置 `implementation.profile = "provider.native-opt-in"` 才选择对应实现；Case ID 不变，同文件其余离线实现继续参加默认回归。
- 该 Profile 保持独立 pytest 隔离。运行方使用已有受控测试账号、路线、模型及隔离环境；目录和 Planner 不获取凭据，不转授配置管理权限。显式选择后遇到缺前提或真实失败，仍按原结果和证据报告。在默认计划中排除的用例没有执行结果，不记为跳过或通过。
- **RunPlan（运行计划）**：一次请求选中的具体 Implementation 列表，固定每个实现的入口、配置和源码摘要。
- **Run record（运行记录）**：一次执行的发起者、状态、输出、逐项结果、产物和报告。
- **功能模块**：`module` 字段的取值来自测试分类表（`management_portal/features/test_framework/taxonomy.py`），它按 SPEC.md 的十一个顶层领域分组，每个模块列出相关的 Design ID。
- **所需功能**：`features` 列出测试所需的可选功能键。Catalog 按当前功能包的 `feature.modules` 匹配测试源码导入。可在文件 docstring 用 `:feature-defaults:` 显式声明整份测试的功能默认值，取一组功能键或单独的 `core`（空默认值）；它替代导入推断。文件和测试的 `:feature:` 在默认值上累加，用于 HTTP、文件等间接依赖。最终空列表表示核心测试。发行按所需功能裁剪测试，Test 工作区可按功能键筛选。
- **WALL 设计点绑定**：一个 Test Case 可以声明它专门验证 WALL 中的某一个设计点（`design_point_ref`，形如 `<来源>#<点>`），WALL 的设计点卡片据此显示对应的测试。
- **Live 演示**：Test Case 可以附带一段只读的步骤演示，帮助读者理解测试在页面上验证什么。

Test Case 的字段：

| 字段 | 含义 |
| --- | --- |
| `id` | `test_` 加 12 位小写十六进制数，全局唯一；规则见“测试目录” |
| `key` | 供人搜索和引用的短名，即首个实现的入口 |
| `title`、`description` | 标题和自然语言说明，取自测试的 docstring；测试没有 docstring 时标题是测试名，说明为空 |
| `importance` | `P0`（最高）、`P1`、`P2`、`P3` |
| `module` | 功能模块 ID；接口另外返回 `module_path`，包含顶层领域与模块的 ID 和显示名 |
| `features` | 所需的可选功能键，按功能声明的顺序；空列表表示核心测试。目录查询的 `feature` 条件取功能键，`core` 匹配空列表 |
| `aspects` | 覆盖角度，非空：`functional` 功能、`ui` 界面、`behavior` 行为、`performance` 性能、`architecture-conformance` 架构约束 |
| `is_design_point` | 是否是当前关键设计点的测试 |
| `design_refs` | 该测试直接验证的 Design ID 列表 |
| `design_point_ref` | 可选；绑定的 WALL 设计点 |
| `lifecycle` | `active`、`needs-review`、`obsolete`、`deleted`（已删除） |
| `implementations` | 实现入口列表 |
| `live` | 可选；Live 演示定义 |

Implementation 的字段：

| 字段 | 含义 |
| --- | --- |
| `id` | 实现 ID，形如 `impl-` 加 16 位十六进制数，目录内唯一 |
| `runner` | `pytest` 或 `tau`；TAU 依赖可选浏览器运行时 |
| `entrypoint` | 入口，例如 `tests/cases/test_x.py::test_y`；目录内唯一 |
| `source` | 源码文件；运行和查看源码时按入口解析当前声明行，目录不保存行号。JSON 定义的源码预览从首行开始 |
| `profiles` | 可以使用的运行配置 |
| `risk` | 执行风险：`no-external-side-effects`、`external-side-effects` 或 `unspecified`（未声明时的取值） |
| `task_prompt` | 仅 `tau`：交给 Agent 的任务说明 |
| `lineage_fixture` | 仅声明了 `external-side-effects` 的 `tau` 实现：需要独立临时团队的理由（见 `decision_c953eab654cd`） |

## 设计点

### 测试目录

- **每个 pytest 测试自动成为 Catalog 中的 Test Case。** `tests/cases/test_*.py` 的顶层 `test_` 函数和 `Test*` 类（或 `unittest.TestCase` 子类）的方法由 `catalog_source.py` 在加载时发现；pytest fixture 不生成用例。显式 JSON 声明的入口归相应用例所有。
<!-- wall: {"key": "42b0749716d58c15"} -->
- **测试的 docstring 是目录条目。** 第一段为标题，其余为说明；末尾可写 `:module:`、`:feature:`、`:importance:`、`:aspects:`、`:design:`、`:design-point:`、`:lifecycle:`、`:risk:`、`:profiles:`。文件 docstring 另可用 `:feature-defaults:` 设置功能默认值。普通字段由测试自身字段覆盖默认值，`:design:` 与 `:feature:` 累加；未声明的字段由 `catalog_metadata.py` 推断。例如：

  ```python
  def test_arrow_history_recalls_own_inputs():
      """输入历史只取当前登录者自己发的消息

      共享会话里按上箭头只取回自己的输入。

      :importance: P1
      :design: decision_f560803947c6
      """
  ```
- **保留的用例 ID 稳定，新测试的 ID 由入口派生。** 仍存在的旧 pytest 入口在 `tests/cases/case_ids.json` 中保留 ID；已删除的浏览器入口从该映射中清除。其他测试 ID 由入口摘要派生。测试移动、改名和显式 JSON 入口的冲突仍由目录同步校验。
<!-- wall: {"key": "db0d87294e8b4f9b"} -->
- **`sync_catalog` 检查、固定和导出目录。** `python -m management_portal.test_framework.tools.sync_catalog` 报告被拒绝的字段和无法解析的源码、测试已经不存在的 `case_ids.json` 条目、按移动规则沿用的 ID，以及测试已经不存在的 `live_cases.json` Live 定义；有错误时以状态 1 退出。它还报告两类需要人处理、但不影响退出状态的问题：标题不含中文的测试（没有 docstring 标题，目录显示函数名），以及设计点已不在设计文档中的绑定。WALL 用设计点标签文字的哈希作点 ID，改写标签就会让绑定失效，除非该点带有 `<!-- wall: {"key": ...} -->` 显式 key。工具按 `<Projects>/<项目>/knowledge_base/<类型>/*__<ID>.md` 读取设计文档，读不到的绑定只计入“未检查”。`--apply` 把沿用的 ID 写入新入口并删除失效条目（在各文件的 `.lock` 文件锁内原子替换）；`--pin-derived` 将当前派生的用例 ID 固定到源码入口，保留已有登记；`--export <路径>` 把完整目录写成一份 `tfi.test-catalog.v2` 文档，供留存证据。`live_cases.json` 继续按入口为自动发现的测试提供 Live 定义。
- **SPEC.md 索引的每份 Design 都要出现在测试分类表中。** `tests/features/test_framework/test_test_framework.py` 检查分类表覆盖 SPEC.md 的全部顶层领域和当前索引的每个 Design ID，并检查每个条目的 `module` 都来自分类表；在 SPEC.md 新增或移动 Design 时，同时把它的 ID 加入对应模块，否则该检查失败。
- **目录校验在读取时进行。** 每个条目必须有合法 ID、`key`、标题和能识别的模块，说明可以为空；`is_design_point` 为真或含 `architecture-conformance` 的条目必须有非空 `design_refs`（含 `architecture-conformance` 而没有声明时默认为 SPEC.md）；Test Case 的 `id`、`key` 以及 Implementation 的 `id`、`entrypoint` 在目录内唯一。模块 ID 必须来自当前分类表；旧模块名没有别名映射。`tests/features/test_framework/test_catalog_from_code.py` 检查仓库目录没有错误。
- **单个条目有错误时，其余条目照常可用。** docstring 中被拒绝的字段（未知字段、未知模块、无效等级）记入 `catalog_errors`，这个测试仍按其余字段和推断值留在目录中；无法解析的源码文件记一条错误，它的测试暂时不出现；重复的 ID、入口或设计点绑定使相关条目进入 `catalog_errors`，其他条目正常返回。
<!-- wall: {"key": "ae08985efa54f238"} -->
- **目录按源码文件缓存。** 每个测试文件按修改时间和大小缓存解析结果，任一来源文件变化时重建目录；首次构建需要解析全部测试文件，之后的读取只检查文件状态。ResourceService 的 `test` 资源按同一组来源文件判断是否需要刷新。
- **条目只在源码中修改。** Test 工作区和接口都不能修改条目：标题、说明、分类、WALL 设计点绑定和 `lifecycle` 写在测试的 docstring 或显式用例 JSON 中，随代码评审和提交生效。删除一个条目就是在 docstring 中写 `:lifecycle: deleted`。
- **一个 WALL 设计点最多绑定一个 Test Case。** docstring 字段 `:design-point: source#point` 设置绑定，同时把条目标记为设计点并把来源文档加入 `design_refs`；显式用例 JSON 设置 `design_point_ref` 时必须自己写 `is_design_point: true` 和来源文档。两个条目绑定同一个点时，两者都进入 `catalog_errors`。Test Case 面板通过 `/api/wall/test-binding` 显示绑定的点在当前用户可访问的 WALL 工程中是否仍然存在。
- **Test Case 也是只读的标准资源。** 资源类型 `test` 的提供者把 Catalog 中的条目发布给 ResourceService，所有人可读；资源地址在 Portal 中打开为 `/wall?case=<id>`。`test` 类型没有修改提供者，`UpdateResource` 对它返回错误。

### 查询与运行计划

默认 `implementation.profile` 为空。目录可展示所有用例；实现声明 `provider.native-opt-in` 时，计划仍要求上面的显式 Profile。

- **筛选条件之间取交集，覆盖角度之内取并集。** 可以按条目 ID、模块、重要级别、覆盖角度、是否设计点、是否有 Live 演示、是否已绑定设计点、绑定的设计点、生命周期和搜索词筛选。搜索词不区分大小写，匹配 ID、标题、说明、模块、`key` 和实现入口。重要级别或覆盖角度取值不合法时返回错误；多选条件只有以列表形式传入才生效。
- **预览计划只说明“现在会运行什么”，不执行任何测试。** 对每个命中的条目，计划选出与请求的执行方式、实现 ID 和运行配置都匹配、且执行方式当前可用的全部实现，并记录每个实现源码文件的 SHA-256 摘要；没有可运行实现的条目列入 `excluded`。
- **声明式 TAU 的历史计划保持可读。** 目录保留其声明和源码摘要以解释既有记录；满足 TAU 运行前提时，新计划可以继续选择它执行。pytest 计划按源码文件摘要校验。
- **未指定条目 ID 时，计划默认排除已删除的条目。** 明确指定条目 ID 时仍可运行已删除条目，用于诊断。
- **启动运行时，服务重新生成计划。** 客户端提交的是选择条件而不是预览结果；预览和启动之间源码或目录如有变化，以运行记录中保存的计划为准。
<!-- wall: {"key": "10a3f2f371ff82d7"} -->
- **纯 TAU 计划形成 Campaign，本地计划只执行 pytest。** 当选中的可运行实现全部是 `tau` 时，计划按模块组织为 TAU Campaign，执行资格及恢复见 `decision_c953eab654cd`；本地与 TAU 混合选择时只保留本地实现，只有 TAU 实现的条目列入 `excluded`，原因为 `tau-campaign-only`。历史 TAU 计划与结果仍可读取。
- **本地运行按 pytest 文件分片，默认失败后继续。** 分片按文件大小均衡，组内单进程执行，组间并发。请求 `fail_fast: true` 时停止其他组；每组入队和取得名额后都核对源码摘要与声明，等待期间变化的实现记为 `error`。
- **运行结果只记录执行事实。** 运行记录不修改 Test Case，也不修改 Design；一次通过不代表发布已被批准。

### 运行记录与权限

运行记录的索引与详情由同一持久化 owner 管理。Web 进程和独立执行器并发创建、追加结果或修改状态时，对完整读改写持有跨进程文件锁；读者在同一锁下取得一致视图。每次替换文件使用独立临时文件并原子提交，记录权限为 0600，避免并发运行相互覆盖。锁仅覆盖状态读写，不覆盖用例执行或等待。


- **所有登录用户都能查看测试目录、运行记录和演示，并能预览计划。**
<!-- wall: {"key": "8a4fde8f7ea1acf3"} -->
- **测试操作沿用 Web 的会话或 Resident 凭证认证。** `/test/api/` 在认证成功后提供运行、报告删除和模块管理入口，当前不另设 `test_lab` 系统能力检查。此入口不绕过运行发起者约束、活动状态校验或后续业务资源的正式授权；通用认证与权限规则见 `decision_b820faf42218`。
<!-- wall: {"key": "05144a9e88f5a7cc"} -->
- **只有运行的发起者可以取消运行。** 服务端比较认证身份与 `created_by`；已结束的运行原样返回，未结束的运行进入取消流程。取消请求不等于被测输入已终止。
<!-- wall: {"key": "a215e09fc162cad9"} -->
- **服务保留全部未结束的运行；已结束的运行记录与证据保留七天。** 期限从运行结束时间开始计算，不因创建新运行或报告数量超过 100 条而提前淘汰。已通过接口认证的调用者也可以批量删除已经结束的报告。证据与产物目录的删除和期限按《目录与路径协议》（decision_4aa13bc21e8e）处理。
<!-- wall: {"key": "19a59be42ceae11a"} -->
- **一次运行属于执行它的进程。** 本地运行和 TAU Campaign 都由各自的测试执行进程执行，Web 重启不影响它们。执行进程在运行结束前退出时，Web 在启动时或下一次读取这条运行时重新启动执行单元：已经开始的本地运行记为 `error`，TAU Campaign 由新的执行进程从已记录的 Resident 消息继续。仍在运行的执行进程继续拥有自己的运行，其他进程不抢占。

## 接口协议

运行和 TAU 工作台也使用 `builtin:test_framework`。预览、开始、读取、取消及删除直接调用 Test 运行属主，TAU 人员轮换与准入读写沿各自的权限和版本检查。页面在未知提交结果下保留本次写入键，已受理的运行可按原 ID 读回。准入修改仅向当前获授权的管理员开放。

Test 页面通过已安装的 `builtin:test_framework` 工具读取目录。`GetTestCatalog` 支持概览、工作区和带筛选条件的分页，`QueryTestCaseIds` 返回匹配的用例 ID。`GetTestCase`、`GetTestCaseSource` 和 `GetTestDemo` 分别读取用例、已登记实施的源文件和 Live 描述。浏览器沿当前会话调用，Resident 需提供所在的 Lineage 并通过成员校验。Live 文档和媒体继续使用各自的 HTTP 入口。

所有接口都要求有效的 Portal 登录或 Resident 凭证，未认证返回 `401`。写接口还受 Portal 的同源和请求大小保护。页面通过目录响应中的 `access.actor` 和 `access.can_operate` 决定按钮状态；安全边界是服务端的检查。

| 接口 | 权限 | 作用 |
| --- | --- | --- |
| `GET /test/api/catalog` | 登录 | 目录与摘要；`projection=workspace` 时返回精简版本 |
| `GET /test/api/catalog/query` | 登录 | 只返回匹配的条目 ID |
| `GET /test/api/catalog/case?case_id=` | 登录 | 单个条目的完整定义 |
| `GET /test/api/source?case_id=&implementation_id=` | 登录 | 实现入口的源码文本 |
| `GET /test/api/demo?case_id=`、`GET /test/api/demo-frame` | 登录 | Live 演示定义和沙盒演示页面 |
| `GET /test/api/run?run_id=` | 登录 | 一条运行记录 |
| `GET /test/api/tau/residents?module=` | 登录 | TAU 模块 Resident 状态（见 `decision_c953eab654cd`） |
| `GET /test/api/tau/admission` | 登录 | TAU 准入状态：Society 持有的 `tau` 应用目标配置（含 `admission_paused` 与修订号）和当前用户是否可以管理（`can_manage`，即是否 Portal 管理员） |
| `POST /test/api/preview` | 登录 | 预览运行计划 |
| `POST /test/api/run` | 已通过接口认证 | 启动运行 |
| `POST /test/api/run/cancel` | 运行发起者 | 取消运行 |
| `POST /test/api/runs/delete` | 已通过接口认证 | 删除已结束的报告 |
| `POST /test/api/tau/resident/rotate`、`/configure` | 已通过接口认证 | 轮换或配置 TAU 模块 Resident（见 `decision_c953eab654cd`） |
| `POST /test/api/tau/admission` | Portal 管理员 | 暂停或恢复接收新的 TAU Campaign：请求体 `paused`（布尔值）和 `expected_revision`；暂停不影响已经开始的运行，创建 Campaign 的持久受理在共享准入锁内核对该配置 |
| `POST /test/api/tau/cleanup/retry` | 运行发起者 | 恢复终态模块组的团队回收：请求体 `run_id`、`group_id`（见 `decision_c953eab654cd`） |
| `POST /test/api/tau/delivery/settle` | 运行发起者 | 结算一次明确被拒绝而仍待定的投递：请求体 `run_id`、`group_id`、`case_id`、`request_id`（见 `decision_c953eab654cd`） |

错误的通用含义：条目、实现或运行不存在返回 `404`，权限不足返回 `403`，输入无效（包括目录校验错误）返回 `400`，其他异常返回 `500`。

### 目录查询

`GET /test/api/catalog` 的查询参数为：`search`（单值）；可重复的 `importance`、`module`、`aspect`、`lifecycle`；只识别字面 `true` 或 `false` 的 `is_design_point`、`has_live` 和 `has_design_point_ref`；单值 `design_point_ref`。响应 schema 为 `tfi.portal-test-framework.v2`，包含：

- `summary`：命中条目的总数、设计点数、没有实现的数量、待检查数量和按重要级别的计数；
- `catalog_errors`：格式错误或重复的条目及原因；
- `filters`：可选的重要级别、分类树和覆盖角度；
- `module_counts`：每个模块的条目数；
- `capabilities`：pytest 和 TAU 两种登记方式及当前可用状态、两种运行配置；
- `cases`：命中的完整条目；
- `recent_runs`：保留的全部运行摘要，按新到旧；
- `tau_residents`：有条目的模块的 TAU Resident 投影；
- `access`：当前用户及是否可以操作。

`projection=workspace` 时 schema 为 `tfi.portal-test-workspace-catalog.v1`，`cases` 中每条只含浏览所需的字段（ID、`key`、标题、重要级别、模块、覆盖角度、设计点、绑定、生命周期、执行方式列表和 Live 定义），完整定义通过 `catalog/case` 按需读取。`GET /test/api/catalog/query` 使用相同参数，返回 `tfi.portal-test-catalog-query.v1`、`case_ids` 和 `count`。

`GET /test/api/source` 只读取目录中登记的实现源码，文件必须位于仓库内，返回路径、内容、起始行和入口。

格式标签的新写入使用上述 `tfi.*`。具有严格 schema 判定的读取入口只接受精确的当前格式名与版本，由 `management_common/format_tags.py#schema_matches` 统一判断；错版本、额外空白或其他前缀均不接受。格式校验不改变其他字段校验、摘要、身份或幂等语义，不因读取而写回或批量改写历史记录。

### 预览与启动

`POST /test/api/preview` 的请求体：

```json
{
  "select": {"case_ids": [], "modules": [], "importance": [], "aspects": [], "lifecycle": [], "search": "", "is_design_point": true},
  "implementation": {"runners": [], "implementation_ids": [], "profile": ""}
}
```

纯 TAU 运行的 `implementation` 还可以带 `max_parallel_modules`、`resident_account_id` 和 `resident_runtime`（见 `decision_c953eab654cd`）；在其他运行中使用这些字段返回 `400`。本地运行的 `implementation` 可以带布尔值 `fail_fast`（默认 `false`）；用于 TAU Campaign 或取值不是布尔值时返回 `400`。成功响应 schema 为 `tfi.portal-test-run-plan.v2`：

| 字段 | 含义 |
| --- | --- |
| `plan_id` | `plan-` 加请求与结果内容摘要的前 16 位 |
| `request` | 规范化后的请求（含默认的生命周期筛选） |
| `selected` | 每个将要执行的实现：条目信息、实现定义、执行方式、运行配置、实现风险 `risk` 与配置风险 `profile_risk`、`source_sha256` |
| `excluded` | 命中但没有可运行实现的条目及原因 |
| `selected_case_count`、`selected_implementation_count` | 选中的条目数和实现数 |
| `execution` | 执行方式：`batch`（本地运行；每个分组有 `group_id`、`label`、`runner`、`lane`（`isolated` 或 `live`）、`slot`、`item_indexes` 和 `continue_on_failure`），或 `parallel-modules`（TAU，每模块一组、受阻后继续下一用例，附并发上限） |
| `campaign` | 纯 TAU 运行为 `tau`，否则为空 |
| `executable` | 是否至少有一个可运行的实现 |

`POST /test/api/run` 接受同样的请求体（兼容写法：只给 `case_id` 时等同于只选这一条），计划不可执行时返回 `400`，成功时返回新建的运行记录。运行 ID 为 `testrun_` 加 16 位小写十六进制数。接口没有幂等键，重复提交会创建多个运行。

### 运行记录

本地自动化运行保留排队、运行、取消、通过、失败、错误和前提不足等状态及其失败分类。TAU 的排队、运行、取消和框架异常只描述执行管理；每个用例交付使用报告，状态为 `reported`。报告中的过程说明走完、受阻或未开始，问题按产品、用例、执行偏差与工具分类，并按阻断、影响使用、小问题分级。具体报告协议由 decision_c953eab654cd 定义。

运行记录包含发起者、执行进程身份、冻结计划、开始和结束时间、逐项结果、分组和汇总报告。本地分片按程序断言统计通过与失败；TAU 按使用报告统计过程和问题，不计算证据完整性通过率。缺少截图、计时、因果说明或结构化材料时注明未记录，不改判产品结果。

`POST /test/api/run/cancel` 接受 `run_id`：已结束的运行原样返回；否则记录进入 `cancelling`。本地运行的执行进程在下一次写入进度时（至多约 2 秒）看到这个状态，向各组进程发送 `SIGTERM`，10 秒后仍未退出时发送 `SIGKILL`；TAU Campaign 的执行进程在等待 Resident 时读到这个状态，通知正在执行的 Resident 输入停止。执行结束后写入最终状态。`POST /test/api/runs/delete` 接受 `run_ids` 列表：去重后，只要有一个 ID 不存在或运行尚未结束，整批拒绝；成功时删除记录；证据与产物目录的删除和期限按《目录与路径协议》（decision_4aa13bc21e8e）处理。接口返回 `tfi.portal-test-run-deletion.v1`、`deleted_run_ids`、`deleted_count` 和 `artifact_warnings`（产物清理失败的说明）。

## 实现说明

### 状态保存位置

测试框架的实例状态保存在清单所选实例的 `runtime/test-framework/<部署>/`，由 `paths.py#state_root` 解析：

| 文件 | 内容 |
| --- | --- |
| `tau-residents.json` | TAU 模块与 Resident 的绑定 |
| `target.json` | TAU 的测试目标（schema `tfi.portal-test-target.v1`）：明确选定的受测 Dev 部署及其期望的运行 `build_id`；缺失或无效时 TAU 不可用。环境变量 `PORTAL_TEST_TARGET_FILE` 可指定其他路径；该文件不入 Git |
| `runs.json` | 运行索引，`runs` 数组中每条运行一行摘要 |
| `runs/<run_id>.json` | 每条运行的完整记录 |
| `run-artifacts/<run_id>/` | 本地运行每组的完整输出和 `results.jsonl` 测试事件；历史 TAU 用例的证据 |

实例并发名额保存在 `runtime/test-slots/`。同一实例的 Dev、Release 执行进程共享该目录。

记录文件权限为 `0600`，目录为 `0700`。运行列表只读取索引中的摘要，打开详情时才读取完整记录；一次运行的输出或状态变化只重写它自己的记录和索引中的一行，其他运行不受影响。聚合输出只保留最后 180000 个字符。

### 测试执行进程

Windows 使用 `native_executor.py` 启动本站 Python 执行器：在运行前脱离 Web 的 Job，加入独立 Windows Job，以低于正常的进程优先级运行。每个运行的 `executor.lock` 由执行进程持有至退出，重复启动只返回已占用；`RunRecords` 仍是认领、取消、恢复和结果的唯一事实源。启动确认前完成依赖与运行记录读取，失败保留本次 `executor.log`；宿主不允许 Job 脱离时显式失败，不降级为会随 Web 被杀死的进程。Web 关闭不终止已启动执行器，崩溃释放原生锁后按现有进程身份规则恢复。Windows 本地运行保留八小时上限，TAU 不设整体运行时长上限。环境沿用原白名单，TAU 数据库设置由本站 PostgreSQL 环境文件加载到子进程环境，不写入命令行。

Web 进程创建运行记录（`queued`）后，用 `systemd-run --user` 启动一个临时单元 `tfi-testrun-<16 位十六进制>`，在 Web 所在代码目录中运行 `python -m management_portal.test_framework.executor --state-root <状态目录> <run_id>`。单元位于 Web 的 cgroup 之外，CPU 与 IO 权重为 20（默认 100）、nice 为 10。单元名称按运行 ID 确定，同一运行在同一时间只能有一个执行单元。启动失败时运行直接记为 `error`。

本地运行的单元最长运行 8 小时，只接收状态目录、实例名、`PATH`、portal-test 存储状态路径和名额目录这几个环境变量，不接收数据库地址或其他密钥。TAU Campaign 的单元不设运行时长上限，接收发起进程中全部不含密钥的 `PORTAL_*` 变量：服务套接字、ISA 套接字路由、SocietyService 与 ResourceService 的客户端模式、NATS 地址、实例目录和 TAU 测试设置，使它与 Web 用同一方式调用 Resident；数据库地址由单元从 PostgreSQL 环境文件（`PORTAL_POSTGRES_ENV_FILE`，默认 `~/.config/tfi/portal-postgres.env`）读取，不出现在命令行中。

执行进程先在运行记录的锁内认领运行并写入自己的进程身份：`queued` 改为 `running`；尚未开始就被取消的运行直接记为 `cancelled`；已有存活执行进程或已经结束的运行不执行。原执行进程已经退出时，TAU Campaign 由本进程接管，保持 `running` 或 `cancelling`；已经开始的本地运行无法继续，记为 `error`。TAU Campaign 随后按模块执行（见 `decision_c953eab654cd`）；本地运行为计划中的每组启动一个线程，各组并发执行。组内进程的输出、逐项结果和分组状态先在内存中累积，每 2 秒合并成一次记录写入；同一次写入读回的状态是 `cancelling` 时开始停止。全部组结束后，执行进程按各组状态写入最终状态。

pytest 和保留的 TAU 任务共用主机并发预算，默认 32 个名额，可用 `PORTAL_TEST_MAX_CONCURRENCY` 设为 1–32。pytest 分片每组 1 个；Live 组另受全主机 1 组限制。名额由文件锁持有，进程退出后释放。无空闲名额时分组保持 `queued`。

### 执行方式

| 执行方式 | 执行内容 | 结果判定 |
| --- | --- | --- |
| `pytest` | 每个分片运行一次 `python -m pytest -q --tb=short -p no:cacheprovider -p management_portal.test_framework.pytest_results --continue-on-collection-errors @<入口列表文件>`，普通组另加 `--basetemp=/tmp/tfi-pytest-<随机十六进制串>`，不在失败后继续的组另加 `--maxfail=1`；插件 `pytest_results` 把每个测试的开始、各阶段结果和收集错误逐行写入组目录的 `results.jsonl`，普通组的临时目录位于该组 bwrap 私有 `/tmp`，组结束后随隔离环境销毁；短路径避免 Unix socket 地址超长。Live pytest 使用 pytest 自己分配的唯一临时目录，保留当前用户的 `XDG_RUNTIME_DIR` 与 `DBUS_SESSION_BUS_ADDRESS`，供明确声明的 systemd 用户单元测试使用。报告插件在加载时保存文件打开函数，测试对文件访问的临时替换不能中断报告写入 | 入口匹配的全部测试（含参数化实例和类内方法）都通过即 `passed`；任一阶段失败即 `failed`，失败在分片运行中就写入记录；全部跳过为 `unsupported`；文件无法收集为 `failed` |
| `tau` | 由模块 Resident 执行真实使用任务（见 `decision_c953eab654cd`） | Resident 返回的过程、问题清单与性能体验报告 |

进程退出后仍没有结果的实现：已有取消请求时记为 `cancelled`（失败即停时摘要写明“失败即停”）；进程被信号终止时记为 `error`，摘要写明信号名称和编号（无法识别的编号写为“未知信号”）；其他情况记为 `error`，摘要写明退出码。负的退出码只说明进程收到了信号，不能据此判断是谁发送的；排查时需要把运行时间、执行单元名与服务重启日志对照。框架不自动重试。

### 隔离

`isolated` pytest 组在 bwrap 沙箱运行：独立 PID、IPC 和 UTS 命名空间，私有 `/tmp`，无网络，隐藏凭证和 Portal 状态。数据库与状态隔离由测试配置完成；Live 组不进沙箱。

Portal 的真实状态目录（当前运行用户的 `~/.local/state/tfi-portal` 和当前测试框架状态目录）在沙箱中被替换为组目录旁的空白目录，只有本组自己的产物目录重新挂回。组结束后，替换目录中出现的文件说明有测试写入了真实状态：这些路径记入分组的 `isolation_holes`，分组和运行至少记为 `failed`，隔离失败产生的夹具与取出的排查证据按《目录与路径协议》（decision_4aa13bc21e8e）分别清理和保留。

`live` 组不进沙箱，在当前唯一的 DEV 上以 portal-test 身份运行，同一时间全主机只有一个 Live 组执行。执行进程本身也不进沙箱，它负责写运行记录。TAU Campaign 不进沙箱，它的用例由模块 Resident 在当前真实 DEV 上执行。

### 进程重启后的恢复

每条运行记录保存执行进程的身份 `executor`（主机、启动 ID、PID 命名空间、PID 和进程启动时刻；排队中的运行保存创建它的 Web 进程）。Web 启动时检查所有未结束的运行，读取单条未结束的运行时也检查它；执行进程仍然存活的保持不变。执行进程已退出时：已经开始的本地运行记为 `error`（“测试执行进程在运行完成前退出。”）；其余运行（TAU Campaign 和创建后还没有执行进程认领的运行）由 Web 重新启动执行单元，同一运行每 30 秒至多重启一次，启动失败留待下一次读取重试。PID 命名空间与当前进程不同的身份无法判断，按存活处理；构建测试框架服务本身不做任何恢复。TAU 接管原调用、恢复准备失败但仍有有效调用、取消收尾与提交前后源码摘要的专有规则统一见 `decision_c953eab654cd`“真实使用与恢复”；不得因重新启动执行单元重复投递业务。

### Live 演示定义

条目的 `live` 定义有两种模式：`direct` 在登记的本地真实页面执行具名适配器步骤，必须声明 `risk: "read-only"`、`adapter` 和非空的 `direct_steps`（每步有 `capability`）；`sandbox` 在隔离的沙盒页面中回放 `steps`（每步有 `action`）。两种模式的 `target` 都必须是站内路径。`GET /test/api/demo` 返回登记的演示定义，未知条目返回 `404`，没有演示或定义无效返回 `400`；`GET /test/api/demo-frame` 返回沙盒页面，并附带禁止外部连接、表单和子框架的内容安全策略。演示的页面呈现见 `decision_f2a6a5dd4646`。

### 运行记录恢复与维护

Run 文件是真值，摘要索引不能单独证明终态或清理完成。恢复在同一锁内检查每条选中 Run，完成本地失联收尾并生成无主接续集合；已有执行身份保护与原生执行单元互斥保持。批量维护先选终态未完成的资源清理，域动作在记录锁外执行；回执提交时重新核对当前 Run，保留并行字段并跳过已删除、活跃或已完成项。先提交每条记录，再一次提交索引；跨文件写入失败由后续真值扫描恢复。 连续相同清理失败不重复追加诊断摘要，但仍实际重试并报告失败。回执及详情未变化时不重写真值；索引修复独立于回执是否变化，真实记录变更仍遵守记录先写、批末提交索引的顺序。目录删除仍以已提交的持久清理意图为前提。

### 一次测试的流程

```text
测试源码（docstring）+ 按目录位置识别的显式用例 JSON + case_ids.json
  → 构建目录并校验（错误条目进入 catalog_errors）
  → 查询与筛选
  → 预览：选出可运行的实现并记录源码摘要
  → 启动：重新生成计划，创建运行记录（queued）
  → 本地运行：启动测试执行单元 → 认领运行 → 各组取得主机名额后并发执行（isolated 组在沙箱中）
    TAU Campaign：启动测试执行单元 → 认领运行 → 按模块并发、组内逐项执行（不进沙箱，作用于当前 DEV）
  → 核对源码摘要；结果、输出与产物写入运行记录（本地运行每 2 秒合并写入一次）
  → 最终状态；发起者可在此前取消
```

测试源码和显式用例保存长期的测试意图，运行计划保存本次选择和源码身份，运行记录保存执行历史。三者分开保存，所以修改条目说明不会改写旧运行，源码变化不会悄悄套用旧计划，一次失败也不会改变 Design。

测试用例面板的分区展开状态与用户偏好由 `decision_f2a6a5dd4646`“Test Case：理解一个条目”定义；运行记录不承担界面偏好存储。

TAU 模块的跨进程占用、容量等待及失败清理恢复统一见 `decision_c953eab654cd`；本 Design 定义通用运行记录，保留期限统一按《目录与路径协议》（decision_4aa13bc21e8e）执行；未结束 Campaign 同其他未结束运行一样不会被到期清理淘汰。



## TAU 使用报告

TAU 让 Agent 像真实用户一样完整使用产品，再报告使用中的问题。每个用例产出一份使用报告，包含三部分：

- **过程**：用户目标、实际操作、流程是否走完；未走完时写明停在哪一步及原因。
- **问题清单**：每条写现象、发生步骤、截图或原始响应，以及严重程度。问题分为产品问题、用例问题、执行偏差和工具问题；严重程度分为阻断（无法继续）、影响使用和小问题。
- **性能体验**：关键步骤的耗时，哪里慢、慢多少；优先记录创建、首次加载、关键操作、删除与重启后恢复。

计时、截图、原始响应和因果关系是帮助理解问题的材料。没有记录的写“未记录”，可补充观察并说明取得时间；不伪造原始记录，不以材料完整性给用例判通过或失败。没有录下截图也可以报告实际看到的现象。

用例步骤、等待条件或接口用法与产品设计不符时，修正用例并在报告归入用例问题。模型没有按用例操作归入执行偏差；辅助脚本或观察工具出错归入工具问题并修工具。它们不计为产品问题。

发布和重启是正常使用环境的一部分。短暂报错后等待、刷新或重新连接，能够继续就记录恢复过程和耗时，不列为产品问题。重启后操作仍卡死、数据丢失或必须人工处理才列为产品问题。网络中断本身也不代表产品故障；无法继续时说明环境限制和停留步骤。

报告不要求每步原样一次成功，不要求完整计时或因果链，也不因漏记材料安排重跑。验证修复时按受影响的真实用户行为选择复验范围。
