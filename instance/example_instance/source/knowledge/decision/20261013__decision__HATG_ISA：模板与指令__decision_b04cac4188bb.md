---
kb_id: decision_b04cac4188bb
type: decision
project: AI员工
created_at: '2026-10-13'
version:
  number: 82
  created_at: "2026-10-13"
  created_by:
    user: ""
    agent: "resident_e8fc8c899f00"
  updated_at: "2026-12-05T09:26:10Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/hatg/catalog/template.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/templates/__init__.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/lineage_templates.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/lineage_template_graph.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/template_store.js
  related:
  - decision_898b8911a2ff
  - decision_5b5653c3eaa5
  - decision_4637ca4a69e2
  - decision_d19b9909a674
  - decision_22227d0ad075
  supersedes: []
  derived_from: []
---
# HATG ISA：模板与指令

模板是跨 Lineage 共享的可编辑配方：把可复用的提示词、结构、脚本或组队行为保存为一份资料，施加时将参数与当前目标交给对应模块执行。模板独立存储，不属于某个 Lineage，也不依赖创建者继续存在。模板指令由 SocietyService 执行，指令类别为 `template`；共同调用格式与错误语义见 decision_898b8911a2ff。

## 模板与 Function Block

模板描述如何产生结果；Function Block 保存一个 Lineage 中真实元素的归属与呈现。结构模板施加后，Resident、组件和连线都是普通 Lineage 元素，新建元素可以封装为 Function Block。Function Block 通过 `elements` 引用这些元素，`template_id` 只记录来源。它不从模板动态读取运行定义，也不以模板正文充当自身内容。

模板更新、删除或恢复内置内容，都不会自动修改已经施加的结果。画布中的修改也不会自动回写模板。需要复用调整后的结构时，显式从选区或 Function Block 创建新模板。需要对一类现有结构重复做同一种改动时，使用带“已有元素”的结构模板（见“改写已有结构”）；施加后的 Function Block 是独立的图元素，与来源模板不再有关联，改写模板也不会查找或修改任何 Function Block 内的元素。其他对现有图的改动使用普通 Lineage、Function Block 或 Family 指令。Function Block 的归属、布局与边界见 decision_5b5653c3eaa5。

一次施加可以产生两类结果：新建了元素的结构模板和 Family 留下持续存在的协作结构；Prompt、脚本，以及只修改或删除已有元素的结构模板执行一次操作。探索模板执行一次探索启动，留下探索者、候选 Seed 及文件，而不建立持续运行的 Function Block。`behavior.persistent` 表示是否留下持续协作结构，不能据此判断操作没有副作用，或没有持久资源。脚本调用的指令也可以自行创建资源。

## 数据与目标

每份模板的内容字段为 `kind`、`category`、`title`、`description`、`targets`、`parameters`、`body`。`template_id` 是稳定身份；`version`、`created_at`、`created_by`、`updated_at`、`updated_by` 记录版本和真实调用者。内置条目还带 `builtin_key` 与 `builtin_source`。返回给界面时附加 `behavior`、`editor` 与 `application_parameters`，它们由模块按当前内容计算，不是第二份存储事实。`application_parameters` 是本次施加可接受的完整参数说明，原生施加表单与服务端校验使用同一份说明；模板编辑器仍保存原始 `parameters`，不把派生施加说明写回配方。

`kind` 决定执行模块，现有值为 `prompt`、`structure`、`script`、`explore`、`familize`。`category` 是模板资料中的分组字段，可取 `apply`、`structure`、`team`，不参与执行派发；工具箱按 `kind` 分组。单份模板的 `targets` 必须是模块支持目标的非空子集。

| 目标值 | 含义与约束 |
| --- | --- |
| resident | 对一个 Resident 施加；解析后必须恰好有一个目标 Resident。 |
| selection | 对非空选区施加；可以提交 Resident ID 或元素 ID，具体可接受对象由模块校验。 |
| canvas | 对画布空白处施加；不携带 Resident 或元素 ID，可提供放置坐标。 |

`target` 使用 `{kind, resident_ids?, element_ids?, x?, y?}`。目标必须属于 `lineage_id`；坐标必须为有限数值。选区中的普通 Function Block 可以解析到所含 Resident，Family 作为目标时使用其门面。模块继续检查自己的语义，例如 Prompt 至少需要一个 Resident，探索只接受单个 Resident，Familize 只接受 Resident 或已有 Family。

| 模块 | 支持的目标 | 施加结果 |
| --- | --- | --- |
| prompt | resident、selection | 向每个目标投递一次消息。 |
| structure | resident、selection、canvas | 解析角色，查找并改动已有元素，创建普通元素，按设置封装新建元素。 |
| script | resident、selection、canvas | 以施加者身份执行一次 Effect DSL；声明 target endpoint 时按目标分别执行。 |
| explore | resident | Fork 探索者，创建并同步候选 Seed 与文件。 |
| familize | resident、selection | 保留成员，创建门面、steward、Router 与 Family 协作结构。 |

## 模块架构

`management_portal/society_service/templates/` 集中模板职责。`store` 保存模板与内置安装记录；`values` 校验参数并替换引用；`builtins` 提供内置内容；`registry` 定义各模块共用的接口、施加上下文与结果形状；`kinds` 管理模块登记并做通用规范化；`rewrite` 为结构模板查找并改写已有元素；`marketplace` 保存已上架的商店模板快照，并为个人模板计算发布与安装更新状态。每种执行行为由独立模块实现，ISA 适配器只处理指令参数、结果与错误映射。

内置模板是由系统发布内容提供、安装后可编辑的配方。显式发布、更新或新实例安装将已验证源码中的声明交给模板领域安装。普通读取、模板创建和编辑、商店发布以及服务启动只使用已保存的数据，不把当前工作目录中的声明同步进库。

模板领域同时保存可编辑模板、首次安装账本和已发布的恢复原文。恢复原文是声明在发布源码中完成校验与规范化后的模板内容，包含稳定的模板身份、内置键和内容摘要；它不包含用户的编辑。领域 schema 在显式存储安装阶段建立，业务读取不建立或修补表结构。

首次安装登记模板及其内置键。后续安装仅更新仍与上次安装来源一致的模板；用户已编辑的模板保留原内容和版本，用户已删除的模板通过安装账本保持删除。声明的内置键与模板身份不能互换，也不能覆盖其他模板。发布中不再提供的声明保留其已安装身份、账本和最后一份发布原文。

显式恢复从库中最后安装的发布原文重建模板，保持模板身份。恢复不读取工作目录中的声明，也不以用户编辑后的模板代替发布原文；没有发布安装原文的模板不能执行内置恢复。恢复与安装、编辑和删除共用模板领域事务锁，恢复取源与写回在同一事务内完成。

一次显式安装把声明原文、安装账本和可编辑模板的变化作为同一事务提交。任意阶段失败全部回滚；重试相同声明不增加未变化模板的版本或改写时间。多个安装调用按同一领域锁串行执行。发布来源的验证、顺序及跨领域执行由发布或安装入口负责；模板领域只接收该入口已经选定的声明。


发行导出与恢复原文同属模板数据合同：选择导出保留安装账本和已安装的发布来源，包括正文已删除或声明已撤出的来源；新实例从校验过的包显式安装当前声明后，再按原恢复合同使用这些已保存来源。

模板入口负责从 `store` 取得 Family 配方。直接 `Familize`、创建 Lineage 时的 Familize、个人助手和质量成员的自动组装统一经过 `templates.create_family`，向 Family 组装传入配方加载回调。组装在入口授权、范围与成员准入检查以及已有整 Lineage Family 的幂等返回之后调用该回调。`ApplyTemplate` 则把已规范化、校验的同一份 `ApplyContext.template` 配方传入组装，组装期间不重新读取另一版本。Family 组装消费配方和本次参数、角色设置覆盖，不依赖模板持久存储；依赖方向保持入口到存储及执行类型、执行类型到组装。内置安装、用户编辑、删除和显式恢复沿各自既有存储规则执行。

模块实现 `TemplateKind` 接口并导出 `KIND`，通过 `kinds.register(KIND)` 登记。接口包含以下成员：

- `key`、`title`、`targets`：执行类型的稳定键、名称及支持的目标类型。
- `normalize(template) -> dict`：校验和补齐该模块的 `body`。
- `describe(template) -> dict`：返回施加行为，包含 `steps`、`persistent`，需要时附加角色说明。
- `editor() -> dict`：返回正文编辑字段和新建角色说明。
- 可选的 `application_parameters(template) -> list`：按配方计算施加参数说明；未提供时使用配方的 `parameters`。模块负责补充自己支持的创建选项，不能修改传入配方。
- `apply(ctx: ApplyContext) -> dict`：执行施加并返回统一结果。

`ApplyContext` 包含 `lineage_id`、完整 `template`、已校验的 `parameters`、规范化 `target`、真实 `actor`、结果 `title`、`resident_settings`，以及施加者为“恰好一条”的已有连线选定的候选 `match_choices`。新增一种执行类型只需实现一个行为模块并登记其 `KIND`；类型特有的校验、说明、编辑字段与施加逻辑都留在该模块。通用存储与模板指令不复制这种行为，也不要求建立新的模板专属运行引擎。

## 各模块的 body 与行为

### prompt

`ApplyTemplate` 的指令执行契约使用 `body: {message, activation_policy?}`。`message` 是非空文本，可引用模板参数与当前目标。`activation_policy` 默认 `queue`，表示排队并触发处理；`attach_to_next` 表示随下一条请求附加送达。模块逐个目标渲染消息，以施加者身份投递，返回 Resident 与消息 ID，不创建组件或 Function Block。

提示词模板从工具箱拖出时用于填写聊天草稿。正文直接用 `[音频文件]`、`[条目类型]` 等中括号标出需要用户填写的内容；已有 `{{param.name}}` 引用拖入时转换为参数名称或说明对应的中括号提示，保存的模板正文和指令渲染规则保持原样。

拖到聊天输入框时，以纯文本插入当前编辑位置，沿用输入框的附件、草稿持久化和撤销机制。拖到可访问的 Resident 节点时，打开该节点的 Chat，将正文追加到已有草稿，保留附件并聚焦输入框；即使画布有多个已选节点，也只使用鼠标实际落下的节点。聊天切换未成功或已切到另一个目标时不填入。用户补齐占位项后显式发送；拖放不调用 `ApplyTemplate`，也不自动投递消息。显式调用 `ApplyTemplate` 的消息投递语义仍按上段执行。

### structure

`body` 为 `{roles: [], components: [], wires: [], match: [], function_block: true}`。各列表中的每个元素都有模板内部唯一的 `key`。组件声明 `kind`、`title`、`config`；连线声明 `kind`、`source`、`target`，并可带 `source_port`、`target_port`、`config`。连线端点引用局部 key，施加时转换为真实 ID。组件和连线配置遵守普通 Lineage 编译与校验规则。`match` 列出施加时要查找的已有元素，规则见下文“改写已有结构”；没有 match 的模板只新建元素。

可选的 `layout` 记录编辑器图视图中每个角色和组件的位置，形如 `{"<key>": {"x": 40, "y": 50}}`，坐标与 HATG 画布相同。校验时坐标必须是有限数值，保存前保留两位小数，并去掉已不存在的 key。施加保留角色和组件的相对布局：有目标 Resident 时以第一个目标空位为绑定锚点，无目标时以结构中心为锚点，平移到放下位置；缺省位置从同一拓扑布局规则补齐。只有本次新建内容获得这些坐标，目标、Leader、已有对象及外部职责的位置和记忆保持。`from_selection` 把选区在画布上的位置写入 layout，编辑器打开时保持原来的排布。

工具箱拿起和原生拖放共用工坊的真实节点、端口、连线与相对布局投影。可见目标空位是命中锚点，按目标画布当前缩放和平移换算；接近可绑定 Resident 时吸附并同时高亮空位和已有对象，正式施加复用该 Resident。需要目标却未绑定时不显示为可施加；多空位继续遵守各自声明，不因重叠合并不同来源。Family 与角色预览从实际定义派生，Family 显式组装时按同一投影摆放新内容，成员仍是外部锚点。工坊拖入只组合本地草稿，使用同一相对布局和锚点。临时预览不创建对象或执行指令；取消、离开画布、账号或 Lineage 改变、销毁和迟到加载均清除预览，已取消的原生拖动不能再次提交。参数、权限、已有对象匹配及 Effect 确认仍由原施加流程校验。

角色使用 `key`、`from` 及相应起始设置：

- `from: target` 绑定本次目标，不新建 Resident。
- `from: lineage_leader` 绑定当前 Lineage Leader；没有 Leader 时拒绝施加。
- `from: new` 创建 Resident，可声明 `title`、`provider`、`account`、`settings`。
- `from: fork` 从前面已声明的角色派生；`fork_of` 是来源角色 key，`fork_mode` 可为 `full`、`compacted`、`recent`；`recent` 须配整数字段 `fork_recent_rounds`（最少 1）。

包含 target 角色时，选择多个 Resident 会分别施加一份结构；所有 target 角色在每份结构中绑定该次目标。没有 target 角色时只生成一份结构。参数、图配置和所有目标的 Fork Provider 继承链在创建之前检查。新建 Resident、组件、连线取得新 ID，并放到目标附近或给定坐标；`function_block` 为 true 时把本次新建元素封装，目标和既有 Leader 保留在块外。块内元素的 `key` 保留模板局部标识，块的 `template_id` 记录来源。

`CreateTemplate.from_selection` 从真实图生成结构模板。`element_ids` 可直接传 Function Block ID，也可传 Resident、组件和连线 ID；块会递归展开，已选择端点之间的连线一并纳入。选中 Resident 转为 `from: new` 角色，复制 Provider、账号和可编辑运行设置；它不是对话快照。选区外的 Resident 端点转为 target 角色，选区外组件端点必须补入选区。正文中指向已抽取 Resident 的引用转换为 `{{role.key.id}}`。新建模板的标题可由同级 `template.title` 覆盖。

### 改写已有结构

有些结构模板要在目标已有的结构上做改动，例如给目标的每个输入 Event 再接两个新 Resident，或者删掉目标的“次数耗尽”事件并取消它监视的次数上限。目标周围已有什么元素、有几个，在写模板时并不确定。`match` 用一组按形状描述的“已有元素”表达这部分结构，施加时从目标出发在真实图中查找，再对找到的元素保留、删除或修改，同时新建模板中的其他元素。

match 的每一项有局部 `key` 与 `kind`，以及：

- `op`：`keep` 保留，`delete` 删除，`update` 修改。已有 Resident 只能保留；Inspect 与 Watch 连线只能保留或删除。
- `where`：配置字段的等值条件，例如 `{"event_type": "budget.exhausted"}`。条件值可以引用模板参数，不能引用其他已有元素。
- `update`：`op` 为 update 时必填，形如 `{"config": {...}}`，按字段覆盖找到元素的配置；值为 `null` 表示清除该字段。
- `config`、`title`：记录示例图中的原配置与标题，供编辑器显示和比较修改，施加时不参与查找。
- 连线另有 `source`、`target`、可选 `source_port`、`target_port` 与 `count`。端点只能是目标或 Leader 角色、或其他已有元素的 key。`count: one` 要求恰好找到一条，`all` 表示找到几条就各施加一次。

查找的起点是 `from: target` 与 `from: lineage_leader` 角色，没有这两种角色的模板不能声明已有元素。每个已有节点都必须经已有连线连到起点：施加时先找连在已绑定元素上、类型、端口与条件都相符的连线，再把连线另一端绑定到对应的已有节点并检查它的类型与条件。一个真实元素只绑定一个 key，目标与 Leader 不会被当作已有元素找到。Function Block 内的元素（含嵌套块）一律不参与查找：模板施加后形成的 Function Block 是独立的图元素，与来源模板不再有关系，改写模板不会修改它的内部。任何一项找不到时拒绝施加；某个 `count: one` 的连线在同一位置找到多条时，施加要求先选定一条。组合数超过 200 时要求收紧条件。

新建的组件与连线可以连到未删除的已有元素。依赖已有元素的新元素按找到的组合各新建一份：上例中目标有两条输入时，两个新 Resident 各得到两条新的输入连线。依赖关系包括连线端点、`config_from` 和正文中的 `{{match.key.id}}`、`{{match.key.title}}` 引用；新连线还继承它所连新组件的依赖。`config_from: <key>` 让新组件或新连线先复制对应已有元素的配置，再覆盖自己填写的字段，它只能指向同类型且不删除的已有元素。角色不能引用已有元素。

施加分两步完成。第一步对全部目标计算改动；存在未选定的候选、或两个目标的改动涉及同一个已有元素时，在创建任何元素之前报错。第二步创建新角色，然后在同一次图提交中重新查找已有元素并与第一步的结果比较；图已经变化时放弃整次施加，删除刚创建的 Resident，并返回“已有结构在施加时发生了变化”。删除已有元素时，连在它上面的连线与观察这些连线的 Watch 连线一并删除；这种连带删除如果会触及 Function Block 内的元素，施加被拒绝。只有新建元素会被封装进 Function Block；已有元素留在原处。只修改或删除已有元素、不新建任何元素的模板是一次性操作，`behavior.persistent` 为 false，施加后不留下 Function Block。

`describe` 为改写模板依次说明“从目标出发查找已有元素”“删除已有的 …”“修改已有的 …（字段）”，再说明新建内容。

`CreateTemplate.from_selection` 带 `rewrite: true` 时，把选区作为已有结构生成改写模板。选区中第一个 Resident 成为 target 角色；选区中的 Lineage Leader 不是这个 Resident 时成为 lineage_leader 角色。其余选中元素、两端都在选区内的连线以及选中连线的端点成为 match 项，`op` 均为 keep，连线的 `count` 为 one，并记录原配置；Event 组件附带 `event_type` 条件。配置中指向这些元素的 ID 改写为 `{{role.key.id}}` 或 `{{match.key.id}}`。选区不能包含 Function Block 或其中的元素。

### script

`body` 为 `{script, endpoints}`。`script` 是非空 Effect DSL，使用现有解析器与 ISA 执行入口；`endpoints` 默认为 `["target"]`，只支持 target endpoint。选定目标作为 `${endpoint.target}` 传入，并对每个目标执行一次；`endpoints: []` 时执行一次无目标脚本，可用于 canvas。

脚本自身不建立 Effect 组件或 Function Block。每条内嵌指令仍按施加者身份调用并检查权限。成功结果汇总消息回执与返回的运行 ID，模块还可返回 `output`；脚本失败按执行错误返回。一次性执行不表示脚本内多条指令具有整体回滚能力，已经提交的指令按各自语义保留结果。

### explore

`body` 为 `{seed_type, label, count, task}`。`seed_type` 可为 `idea`、`plan`、`other`；`count` 默认为 3，参数替换后必须是 1–12 的整数；`task` 为非空探索任务。`count` 和 `task` 可以引用模板参数。

模块从目标 Fork 一个探索者，在探索者工作区建立候选文件，并在 Lineage 中留下普通 Seed 组件及来源到 Seed 的候选连线。消息告诉探索者任务、文件位置与候选管理规则；每轮结束后同步新增、修改与放弃状态。Lineage 保有候选文件副本，删除探索者不删除已有 Seed 和副本。采纳候选沿普通 Seed 流程从来源 Fork。模板不封装 Function Block。

探索者的起始设置通过 `resident_settings.explorer` 提交，Provider 继承目标。`editor.resident_roles` 明确声明 explorer 为 fork 角色，界面据此提供账号与模型设置。

### familize

`body` 包含 `goal`、`route_threshold`、`review_interval_seconds`、`auto_migrate`、`auto_migrate_priority` 与可选 `resident_settings`、`tasks`；前三项默认分别为空文本、60、86400，自动迁移默认开启，优先级及角色设置遵守 Family Design。路由阈值为 0–100 的整数，回顾间隔为正整数秒。该模块使用这些明确字段，Family 参数不承载任意结构或脚本。

`tasks` 以当前 Family 生成图中的工作场景为键，每项只允许覆盖 `guide` 与 `prompt`。两者为 1–20000 字非空文本；prompt 必须保留 `${facts}`，只允许 facts、guide_path、guide_version 占位符。场景的承接角色及投递结构由运行契约决定。保存和施加前使用同一运行图校验；施加时将配置写入对应连线，之后名册同步保留已有指南与触发提示词。修改模板不追改已施加的 Family。

Family 的施加说明提供布尔参数 `auto_migrate`。配方已声明该参数时保留其显式默认；未声明时从 `body.auto_migrate` 计算默认值。原生施加表单允许为本次新建 Family 选择是否自动迁移，选择在首次角色执行前生效；省略参数按上述默认处理。该选项适用于已编辑的内置模板和自定义 Family 模板，不需要改写它们的存储内容、全局账号默认或既有 Family。

施加保留选中的成员，新建门面、steward 与 Router，生成普通组件与连线，并将成员、内部协作元素及仅服务这些成员的普通工作流纳入 Function Block；块带来源 `template_id` 与 Family 事实投影。已有 Family 可作为嵌套成员，使用其门面参与上层协作。先按 decision_44cf587c1721 的专属组件边界完成收纳，保留内部执行目标；只有外部来源指向成员的 route/target 连线改接门面，门面负责对外身份与消息入口，Router 选择成员，steward 承担内部协调和回顾。Family 生命周期及成员维护由 Family 模块负责。

`resident_settings` 只为 steward、router 提供 Provider、账号和运行设置。门面不运行模型，不要求用户选择 Provider 或模型。施加结果除统一字段外，还包含 `family_id`、三个角色的 Resident ID、成员 ID、改接的连线 ID 及当前 Leader ID。

### Fork 与起始设置

`resident_settings` 形如 `{role_key: {provider?, account?, settings?}}`，用于本次新建角色，不能改变既有目标 Resident。新建角色可选择 Provider；切换 Provider 后，模板中针对原 Provider 的运行默认值不被机械套用。

Fork 的 Provider 一律继承来源。模板或施加参数显式填写相同 Provider 视为无变化；填写不同 Provider，在创建任何角色或图元素之前报错。来源可以是目标、Leader、本次 new 角色或前一个 fork 角色，继承关系沿角色链解析。账号通过同一 Provider 的 `backend_route_id` 指定，`settings` 按常规运行设置更新。界面只显示“Provider：继承来源”，不提供跨 Provider Fork 选项。

## 参数与替换语法

`parameters` 是参数说明列表，每项包含 `name`、`type`，并可带 `default`、`required`、`description`、`options`。名称使用字母或下划线开头的标识符，同一模板内不能重复。支持 `text`、`time`、`integer`、`number`、`boolean`、`enum`、`duration`；time 是有效的 24 小时制时间（HH:MM，可含秒），enum 需要非空选项列表，duration 是正数秒。数字必须有限，布尔值不能冒充整数。施加时提交对象形式的参数值；未知参数、类型不符、缺少必填值均被拒绝。

引用递归作用于支持渲染的正文值：

- `{{param.name}}` 读取施加参数。
- `{{role.key.id}}`、`{{role.key.title}}` 读取角色身份与标题；`{{role.key.ids}}` 返回该角色所有 ID 的逗号分隔文本。
- `{{match.key.id}}`、`{{match.key.title}}` 读取结构模板本次找到的已有元素，可用于新建组件、新建连线和已有元素的 update；被引用的已有元素不能是将删除的元素，角色设置与 where 条件不能使用这种引用。
- `{{lineage.id}}` 读取目标 Lineage ID，`{{block.title}}` 读取本次结果标题。
- `{{param.interval|duration}}` 把数值秒渲染为可读时间，例如 3600 显示为“1 小时”。

值完全由一个引用组成时保留其原始类型，例如 `"max_rounds": "{{param.max_rounds}}"` 渲染为整数；引用嵌在文本中时转为文本。未知参数名、角色名和修饰符在规范化时拒绝。角色引用必须由模块提供；结构角色来自 roles，Prompt 与探索等模块使用 target。

Effect DSL 内的替换使用脚本专用转义器。在带引号的脚本文本中，参数包含引号、换行或类似 DSL 变量的文本时仍按参数内容处理，不把内容拼成新的指令。创建或编辑预览 负责正文校验与行为预览，不执行脚本、不投递消息、不创建 Resident，也不验证只有实际施加目标才能确定的所有运行条件。

## 内置模板（可按实例删除）

| 标题 | builtin_key | 模块与目标 | 内容与施加行为 |
| --- | --- | --- | --- |
| Family | family | familize；resident、selection | 将成员组织为 Family，创建门面、steward、Router 及内部结构。默认路由阈值 60、回顾间隔一天。 |
| Agent Loop | agent_loop | structure；resident | 新建评审角色。目标完成一轮后进入评审，未完成时将意见回给目标，DONE 或轮数上限结束循环。role 可选 critic、questioner、ideator、supervisor，默认 critic；max_rounds 默认 5，task 可编辑。 |
| 固定提醒 | fixed_reminder | structure；resident | 目标每完成一轮就投递同一条 message，由 max_rounds 限制轮数，默认 5。 |
| 定时工作 | scheduled_work | structure；resident | 每天按系统本地时间的指定钟点向目标发送 task，并保留“运行一次”手动入口；仅填写 task 和 calendar_time（默认 09:00，24 小时制）。事件源使用 timezone=local，随机偏移为 0。已有施加结果保持原计划。 |
| Leader Pulse | leader_pulse | structure；canvas | 自动绑定当前 Lineage Leader，按 interval_seconds 投递 prompt，默认每 900 秒。 |
| 修订回流 | revision_return | prompt；resident、selection | 一次投递可编辑的修订 prompt，不建立持续循环。 |
| 扩展想法 | expand_ideas | explore；resident | Fork 探索者，生成 idea 候选 Seed；count 默认 3，task 可编辑。 |
| 扩展方案 | expand_plans | explore；resident | Fork 探索者，生成 plan 候选 Seed；count 默认 3，task 可编辑。 |
| 工坊助手 | workshop_assistant | structure；canvas | 一个 `from: new` 角色，`function_block: true`，Provider 与模型取默认值。由模板工坊在用户的 My Lineage 中创建工坊助手时施加，不在工具箱中显示。 |

内置模板与用户模板一样可复制、删除和恢复，并始终显示在工具箱中；工坊助手例外，它只供工坊创建助手使用。script 是可创建的模块类型，但不占这九份内置内容中的一项。

## 存储与内置生命周期

`templates` 是独立 DomainDatabase 域。`templates` 表按 `template_id` 保存模板正文、参数、元数据与版本审计，`targets`、`parameters`、`body` 使用 JSON 字段，并可由 `installed_from_store_id`、`installed_store_version`、`installed_store_hash` 记录个人副本的安装来源与安装时的内容哈希。`template_store_items` 表按 `store_id`（格式 `store-<12位小写十六进制>`，不占用统一资源类型前缀）保存发布快照、源模板 `source_template_id`、发布者 `publisher`、上架版本 `version`、版本说明 `release_note`、内容哈希 `content_hash`、版本历史元信息 `versions` 与上架标记 `active`。`GetTemplate` 与 `ListTemplates` 返回模板时附带 `published_store`（该模板对应的商店条目摘要）与 `store_status`（安装来源、已装版本、最新版本、是否有更新 `has_update`、本地内容哈希是否已偏离安装版本 `locally_modified`）。两张表都不保存 Lineage 中的已施加实例，Function Block 归属和图元素仍由 Lineage 存储负责。

`installed_builtins` 表保存 `builtin_key` 与安装时间，区分“从未安装”和“安装后主动删除”。新版本带来的新 builtin_key 首次出现时自动安装；已经安装后被删除的模板不会因服务重启或刷新重新出现。

内置 ID 根据 builtin_key 稳定生成：`template_` 加上 `SHA256("builtin-template:" + builtin_key)` 的前 12 位小写十六进制字符。`builtin_source` 记录上次安装或刷新所依据内容的哈希。当前存储内容仍与该哈希一致时，代码中的更新可以刷新条目并递增版本；内容已被用户改过时保留用户内容。哈希覆盖模板内容字段，不把审计字段当作用户编辑。

`RestoreTemplate` 按确定的 template_id 读取代码中的内置定义，覆盖当前编辑版本，或重新创建已删除的内置条目，并将其视为已安装。恢复更新 builtin_source 与审计信息；已有记录版本递增，已删除后重新建立的记录从版本 1 开始。自定义模板没有代码来源，不能用 RestoreTemplate 恢复。自动刷新和显式恢复都不回写已施加的图。

## 权限口径

模板是全 Portal 共享的普通资料。各操作沿当前权限方案鉴权，本篇“指令一览”列出默认方案要求；不能把已认证或创建者身份当作模板写入授权（decision_b820faf42218）。模板写入记录真实 created_by/updated_by，施加到 Lineage 的步骤继续按其目标判定。

`ApplyTemplate` 要求目标 `lineage_id` 的 contributor，因为施加可能修改图、创建 Resident 或执行指令。`CreateTemplate` 和 UpdateTemplate 一样要求对“公共内容”有 contributor，因为 Lineage 模板是所有人共用的定义；携带 `from_selection` 时还要求其中 `lineage_id` 的 viewer，因为需要读取图与角色设置。此检查也适用于带选区的创建或更新预览。内嵌 ISA 调用继续使用施加者身份和各指令自己的权限规则。模板不是额外授权凭证。

模板商店的七项操作（`ListTemplateStore`、`GetTemplateStoreItem`、`InstallStoreTemplate`、`InstallStoreTemplateAsNew`、`PublishTemplate`、`UnpublishTemplate`、`UpdateInstalledTemplate`）是指令：“商店”实质是 SocietyService 自己的模板库，发布、安装、更新都在创建或修改模板与 Lineage，与 `ApplyTemplate`、`CreateTemplate` 同属核心对象的原语。它们同样走公共内容权限：`ListTemplateStore` 与 `GetTemplateStoreItem` 要求对“公共内容”有 viewer，`PublishTemplate`、`InstallStoreTemplate`、`UpdateInstalledTemplate`、`InstallStoreTemplateAsNew` 与 `UnpublishTemplate` 要求对“公共内容”有 contributor。业务层同时核验所有权：`PublishTemplate` 允许创建者发布本人的非内置模板，也允许对“公共内容”持有 admin 权限的调用者发布 Resident 自建源模板（不含商店安装副本，保留原创建者归属，人类个人模板仍仅本人可发布）；`InstallStoreTemplate`、`UpdateInstalledTemplate` 与 `InstallStoreTemplateAsNew` 只在调用者本人名下创建或更新安装副本；`UnpublishTemplate` 只允许该条目发布者或对“公共内容”持有 admin 权限的调用者下架。

## 资源类型

模板登记为统一资源类型 `template`（`config/resource-types/template.json`），`ResolveResource`、`ReadResource` 与资源引用都能解析 `template_*`。解析器经 `GetTemplate` 读取模板，返回标题、kind、创建者和可读正文，读权限与 `GetTemplate` 相同；无权读取时按资源接口的规则拒绝。模板的门户链接是 `/template-workshop?template=<template_id>`，打开模板工坊。

## 工具箱与编辑器

HATG 工具箱与工坊左栏共用 ListTemplates 的模板域、目录状态及卡片组件，按同一可见性、分组、顺序和缩略图来源展示；不另建工坊目录或存储。保存、另存、删除、安装、更新和账号切换同步刷新，身份切换清除旧账号条目并拒绝迟到结果。模板是否支持当前目标只限制动作，不影响目录可见性。

工具箱和模板编辑器的样式由页面共享资源加载器加载并等待就绪，样式表留在 document head；HATG 面板替换或关闭不撤销其他面板正在使用的样式。加载失败时保留可重试的 HATG 加载状态。

HATG 画布的控件分在四角：左上是缩放（缩小、百分比、放大、适配全部）；右上是搜索和“…”菜单，整理、跳到 Leader、聚焦与关系筛选收在菜单里，并给画布右边缘的按钮留出位置；左下是工具箱与图例按钮，图例按当前视图显示；右下是小地图。工具箱与图例在鼠标悬停按钮时展开，鼠标可以移入内容区继续操作，离开按钮与内容区后自动收起；键盘聚焦时可展开，Escape 收起，触屏点击切换开合。窄画布中这些控件都保持一行。工具箱抽屉从左下角向上展开，窄画布中自动收束宽度并避开画布右缘的悬浮入口；标题栏右侧依次放置“新建模板”按钮和无边框的商店图标，不再另设“收起”按钮，打开状态不跨页保存。图例与右上菜单独立挂到页面浮层容器，保持 HATG 宿主原有层级，使 Mailbox 入口持续可见。抽屉按模板模块分四组，依次为职责（structure）、角色（暂无模板时显示空态）、组织（familize）、交办（prompt、explore、script，对 Resident 做一次就完的操作）。每张卡片只有缩略图和标题：结构模板的缩略图按模板的组件、连线和角色画成静态小图，施加时要绑定的目标、Leader 角色和已有元素画在两侧边缘并灰显；其他模块按模块画不同的简单图形。标题、说明和操作方式写在悬停提示中。

工具箱只显示内置模板（有 `builtin_key`）和当前登录用户创建的模板（`created_by` 等于当前用户），身份切换时重新读取。用户新建、另存副本或从选区保存的模板，创建者就是自己，因此直接出现在工具箱中；他人创建的模板通过商店安装复制件取得。从商店安装的卡片在源条目有新版本上架时显示“可更新”标记，悬停提示注明版本与本地是否已改动。抽屉顶部的商店图标打开模板商店弹层；“新建模板”在模板工坊中打开一个新的职责模板（structure），实际正文为空（roles、components、wires、match 均无元素），不预置或隐藏 target 角色；目标绑定由用户通过顶部空位工具显式添加，不提供其他模块的新建入口，已有 prompt、explore、script、familize 模板按各自模块的字段编辑。抽屉最下方是默认收起的“原语”组，可把事件、Effect、Seed 等原语拖到画布。

施加模板有两种操作。单击卡片拿起模板：抽屉收起，缩略图跟随鼠标，在画布上按 targets 提示可接受的 Resident、选区或画布；在可接受的目标上单击即施加，按 Escape 或右键取消。也可以直接把卡片拖到目标上。两种操作走同一个施加流程。双击卡片在模板工坊中打开该模板。键盘聚焦卡片时，Enter 等同单击，Shift+Enter 等同双击。

画布有选区时，选区工具条显示“存为模板”与“做成改写模板”；Function Block 菜单也有“存为模板”。它们都通过 CreateTemplate.from_selection 生成模板（“做成改写模板”带 `rewrite: true`，把选区作为已有结构），随后在模板工坊中打开新模板，用户接着修改标题、参数和图。

模板标题、说明、行为步骤、角色说明、施加结果和服务端错误在显示时经过 Portal 的界面翻译：内置模板的中文文案在英文界面显示对应英文。翻译只作用于显示，模板正文、参数值和施加内容保持原文。

## 模板工坊

模板工坊是 Lineage 工作台的一种卡片，与 Chat、HATG、预览、终端用同一套工作台面板，可以打开、关闭、收起和拖动，布局随工作台保存与恢复。工作台初始登记一张默认隐藏的工坊，在顶栏隐藏组件区提供入口，“调整布局”的面板列表也可切换显示；首次显示时才加载模板和助手对话，隐藏不会丢弃当前草稿，同账号、同工作台整页刷新时，已打开工坊的实例身份、位置／标签、显隐和当前模板、商店预览或职责资源随布局恢复；首次默认隐藏只作用于尚未登记的实例，不覆盖已持久的打开状态，主动关闭的标签不强制重开。恢复按实例身份构造一次，先恢复当前资源定位符，再通过领域读取检查权限；不可用资源显示原有错误，不伪装为空白新稿。布局快照不保存正文，dirty 只表示未保存风险，不能充当正文恢复；未保存内容沿用页面刷新提示和正式草稿恢复契约，不自动写入服务端。删除当前模板后，常驻组件回到可新建模板的状态。在 HATG 的工具箱里双击卡片、点“新建模板”或从选区保存时，HATG 请求工作台打开工坊卡片：第一张在 HATG 旁边分屏，之后打开的模板成为同一组里的标签，再次打开同一模板时聚焦已有标签。卡片大部分是画布，助手通过本组件画布／编辑内容区左下角的小图标展开，入口位于工具箱列右侧、编辑区底部，模板信息不再占用底栏或保留占位，沿用 Portal 留白，不常驻右栏占宽。入口固定，不支持拖动或方向键移动；旧工坊拖动坐标不参与定位，也不清理全局 Mailbox／AMA 的位置或偏好。定位以编辑区可见边界为准，不随相机、内容滚动改变，模板信息开合、视图切换、组件尺寸变化、隐藏恢复和整页刷新后重新适配；弹层在组件可用编辑空间内向上展开。悬停连续移入助手，离开整体区域收回，输入焦点和附件／问题等 Chat 交互保持展开。键盘和触屏可等效操作。入口布局、开合与尺寸变化只改呈现；复用原 Chat 实例、会话及未发送输入，多工坊独立，不操作全局 Mailbox／AMA 开关。模板资源链接打开独立页面 `/template-workshop?template=<template_id>`，页面中挂的是同一个卡片组件。

- **进入与切换**：HATG 工具箱标题栏在商店旁提供工坊图标。工坊最左侧是可滚动的双列图标工具箱，各组独立展开／收起且显示折叠标识和 aria-expanded；折叠仅改本面板视图，不改变共用目录或草稿，替代文字列表与左下角抽屉，包含内置及本人创建或安装的模板，隐藏内部工坊助手。按职责、角色、组织、交办分区，空角色组不生成模板。卡片使用共用图标／缩略图，名称与说明通过悬停和键盘焦点提示展示，保留 aria-label 与当前项选中态。单击在当前面板载入模板；有未保存或无效草稿时可保留或放弃，迟到加载不能覆盖新选择或新编辑。HATG 保留拿起／施加动作。
- **顶栏**：标题行位于组件最上方并横跨组件；可直接修改模板名，商店图标放标题右侧，不独占工具箱顶部。图／列表／JSON 为独立的视图分组，保留选中态；恢复内置、删除、Save、Save As 属于另一模板操作组，保留原权限与确认。两组统一使用 Portal 按钮、图标和焦点样式，窄屏按组换行，Save 可达，不混成裸按钮菜单。撤销／重做使用独立的草稿历史控件。右侧按权限保留本人已保存非内置模板的发布按钮或商店预览的安装入口；发布前仍要求先保存草稿。删除后关闭卡片，已施加实例保留。
- **Save 与 Save As**：Save 把草稿存回当前模板，新模板第一次 Save 走 `CreateTemplate`，之后走 `UpdateTemplate`。Save As 用当前草稿 `CreateTemplate` 一份新模板并切换过去。内置模板、他人创建的模板与未安装的商店预览快照（独立页地址为 `/template-workshop?store=<store_id>`）不能 Save，按钮不可用，改动用 Save As 存成自己的模板。两者都先用对应的创建或更新预览校验，服务端错误显示在页面上。保存只写入本人的模板，与发布到商店是两个动作。“从未保存”与“相对当前编辑基线有变化”分开：编辑器初始化完成后建立基线，未操作的新模板、已有／内置模板及商店预览直接关闭不提示；查看节点、缩放、平移和自动校验不构成修改。正文、参数、图结构及需持久保存的位置变化受保护，撤回原值恢复干净。Save／Save As 成功更新基线，失败、无效草稿及助手交回的实际新修改保持保护；关闭、离开页面和模板切换使用同一草稿状态。
- **画布**：结构模板用图视图铺满卡片，打开时以可读比例适配节点，默认不超过 100%，保留约 60% 的下限并可平移浏览；目标、Lineage Leader 与已有元素等施加绑定位置灰显。选中节点或连线时弹出浮动检查器。原语 Event、Effect、Loop、Filter、Selector、Reducer、Seed 在标题行下方、画布上方横排，图标和默认配置来自现有 manifest；绑定空位（目标、Leader、新建、Fork、已有元素）放上方独立小组，不作为左栏角色模板。单击顶部按钮插入，支持拖放；左栏模板拖入时复制其元素，key 与参数冲突自动改名。不支持组合的模板仍在目录中，拖入明确反馈且不改变草稿。配方图按编辑能力禁用原语插入。窄面板顶部横向滚动，Save 与画布保持可见。沿用 Portal 默认／暗色及 liquid-glass 主题变量，并在减少透明或无模糊能力时使用可读的实色表面，不强制切换用户主题。
- **自动计算**：结构模板的分组固定为 structure，`targets` 由图决定：有 `from: target` 角色时为 resident，否则有已有元素时为 selection，都没有时为 canvas。页面不再提供分组和目标范围的选择。说明、参数与施加预览沿用同一草稿控件，放入本工坊范围的 Menu 风格“模板信息”卡，取消底部重复面板与留白。左侧模板卡单击切换，双击等待同一次受保护切换完成后打开信息；取消切换不打开错误资源，迟到加载不得覆盖新选择或新编辑，不重复确认或请求。当前稿标题旁始终提供模板信息入口，未保存新稿不伪造目录卡。信息开合不编辑正文，字段修改共用 Undo/Redo、校验、Save/Save As 与保存失败保护，权限、内置／商店预览及职责实例记忆边界不变。HATG 工具箱的拿起／双击语义不变。
- **配方图**：familize 与 role 根据所引用职责的实际组装结构提供 `editor.graph`。组织相对职责通过 structure 编辑自身原语。配方图由实际结构派生，视图状态独立保留。
- **其他模块**：prompt、explore、script 保留对应的正文、字段或脚本编辑器；没有持久 HATG 结构的模板不生成虚构节点。

草稿历史与 dirty 使用同一编辑内容：图／列表／JSON、Inspector、元数据、参数、结构及位置、助手草稿接收共用撤销／重做。一次拖动为一步，连续文本输入合并；撤销后新编辑清除 redo，切换资源重置历史。Save 成功更新比较基线但不把服务端保存当作可撤销动作；本地撤销到已保存内容时恢复干净，Save As 切到新资源。无效 JSON 原文和失败草稿保留并受关闭保护，可通过本地历史恢复；视图、折叠、缩放和平移、浮层不是内容变更。删除已保存模板、恢复内置、Effect 确认和消息发送不作为可逆服务端操作。职责实例复用本地历史机制，仍由自己的 revision、预览和保存流程提交。

工坊助手每个用户一个，是用户 My Lineage（`lineage_membership` 为 personal、由该用户创建的 Lineage）中的一个普通 Resident，帮用户画职责模板的图。它不加入 My Lineage 中的个人助手 Family，Family 的初始化与同步也不吸收它。用户第一次在工坊里发消息时，页面以 My Lineage 的画布为目标施加内置模板 workshop_assistant，再用 以仅含提示词的 structure 模板通过 `ApplyTemplate` 为它安装固定职责（memory_level 为 session），内容是助手的操作说明；操作说明自带结构写法，不依赖某个项目的知识条目。之后在任何 Lineage 打开工坊，都与同一位助手对话。页面在 My Lineage 中按 Function Block 的 `template_id` 等于该内置模板固定 ID 找到助手，不按名字查找。用户没有 My Lineage 时，对话栏说明原因并停用发送，不在其他 Lineage 中创建助手。对话框使用 Portal 的 Chat 组件，运行设置走助手自己的对话设置。

发给助手的消息只带当前模板的资源引用；新模板尚未保存时注明“新模板，尚未保存”，不附带画布内容。画布有未保存的修改时，输入框上方提示助手看到的是上次保存的版本，旁边有 Save 按钮。

助手不保存模板。它用 `GetTemplate` 读模板，按本篇 structure 一节写出完整草稿（kind、title、description、parameters、body、layout），先用 `GetTemplateCreatePreview` 校验，再写入自己 Workspace 的 `workshop/<template_id>.json`；新模板写 `workshop/new-<页面会话标识>.json`。助手不调用 `UpdateTemplate`、`ApplyTemplate`，也不调用`CreateTemplate`。助手这一轮结束后，工坊用 `ReadResource` 读取这个文件，载入画布成为未保存的草稿；画布上已有用户的未保存修改时，先让用户选择使用助手版本或保留自己的版本。草稿改变 kind 时拒绝载入。用户可以继续修改，最后由用户 Save，模板因此始终记在用户名下。

编辑器提供通用标题、说明、分组、目标范围、参数页与模块内容页，标题旁显示模板的鸽子：内置模板沿用原 Function Block 的鸽子（Agent Loop 0、扩展想法 2、修订回流 3、Family 4、扩展方案 34、Leader 脉冲 35、固定提醒 37、定时工作 38，即鸽子图集的序号），其他模板按 template_id 取鸽子。Prompt 编辑消息正文，并说明中括号占位和填入草稿的用法；脚本使用代码编辑区；专用模块使用 editor.fields。结构模板有图、列表、JSON 三种视图，默认是图视图：

- 图视图用 HATG 编辑区的图形引擎画出模板表示的图。角色画成 Resident 卡片，组件画成原语节点，连线带着端口画出；节点 ID 就是模板内的 key。
- 角色（目标 Resident、Lineage Leader、新建 Resident、Fork）和组件（Event、Effect、循环、Filter、Selector、Reducer、Seed）从画布工具箱加入，单击拿起后单击放下或直接拖放，落在指定位置。Fork 角色以当前选中的角色或第一个角色为来源。
- 先点输出端口、再点输入端口创建连线，端口兼容规则与 HATG 编辑区相同。
- 拖动节点调整位置，位置写入 body.layout。
- 选中节点或连线后，图右侧的检查器显示它的设置，字段与 HATG 编辑区的检查器相同，两处共用同一套元素字段模块：
  - Event 与 Proposal 连线编辑本次调用的参数（例如发给 Resident 的 Prompt：沿用触发来源、固定值、从触发数据取值或拼接），以及接收方不可消费时的策略、积压上限、过期时间和是否附带触发信封；Inspect 连线编辑检查对象，检查对象与 Lineage 中的 Inspect 连线一样保存在连线顶层的 `observations`。
  - Event 选择事件类型并填写该类型的参数；Effect 编辑脚本与具名端点，可从指令列表插入调用行；Loop 设置最大轮数与停止后的行为；Filter、Selector、Reducer 设置实现方式、Prompt 与各自的规则。
  - 新建与 Fork 角色选择 Provider、账号和模型，Fork 角色还选择来源角色与 Fork 模式；目标与 Lineage Leader 角色说明施加时由谁担任。
  - 每个元素都可以在“配置 JSON”（角色为“起始设置 JSON”）中直接编辑完整内容。

  检查器的修改直接写入模板草稿，点“保存”才写入模板。施加后才有意义的内容不在模板中显示，包括立即触发、运行状态、等待队列、资源地址和已保存脚本的诊断。绑定到模板参数的设置保存 `{{param.<name>}}`：数字和选项字段以文本显示这个引用，修改其他设置时引用保持不变，填入具体值即解除绑定。
- 检查器的 key 字段可以改名。修改角色 key 会同步改写连线端点、Fork 来源、layout，以及标题、设置、脚本和连线配置中引用该角色的 `{{role.<key>.id}}`、`{{role.<key>.ids}}`、`{{role.<key>.title}}`；只替换 key 完全相同的引用，前缀相同的其他角色不受影响。按 Delete 或“移除”删除选中元素，节点连同其连线一起删除，连线连同观察它的 Watch 连线一起删除。
- 已有元素（match 项）画成带“已有”标记的节点与连线：保留为灰色虚线框，修改为琥珀色，删除为红色并划掉标题；连线标签写明“已有”、类型与查找数量。画布工具箱“空位”组的“已有元素”添加一个待查找的节点，默认是 Event，可在检查器中改类型。两端都是目标、Leader 或已有节点的连线，可在检查器“这条连线”中选择“施加时新增”或“已有，施加时查找”。对已有元素按 Delete 只把它标为删除；“移出查找”才把它从模板中去掉。已有 Resident 不能删除。
  - 检查器为已有元素显示“施加时”（保留、删除）、连线的“查找数量”（恰好一条、全部逐条施加）与 Event 的“事件类型条件”，下方是与 HATG 编辑区相同的设置字段。在保留的元素上修改设置，元素自动变为“修改”，只把改动的字段写入 `update.config`，原配置保留在 `config` 中用于比较；“撤销修改”恢复为保留。
  - 新建组件和连线的检查器可选“沿用已有元素的设置”，对应 `config_from`。

列表视图与 JSON 视图编辑同一份 body；列表视图另有“已有元素”一页。编辑过程通过 `GetTemplateCreatePreview` 或 `GetTemplateUpdatePreview` 获得规范结果与 describe 预览，保存时才写入模板。

`editor.fields` 的字段说明包含 `name`、`type`、`label`，并可带 `default`、`options`、`multiline`、`language`、数值范围等。需要配置新建角色时，结构模板读取 body.roles 中的 new/fork；其他模块提供 `editor.resident_roles`，每项含 `key`、`title`、`from`，以及可选 Provider、账号、settings、说明。Family 提供 steward/router，探索提供 explorer。新增模块的角色表单复用这一描述。

提示词以外的模板施加时存在参数或新建角色则展示参数与起始设置表单，同时显示行为预览；持续结构可填写结果标题。没有参数也没有新建角色时直接施加。带已有元素的结构模板在施加前总是打开施加表单：表单以 `GetTemplateApplyPreview` 按目标列出会找到、修改、删除的元素和将新建的数量，同时在画布上标出这些元素；某个“恰好一条”的连线找到多条时，表单提供候选下拉框，选定结果作为 `match_choices` 提交。工坊提供 Save As、删除与恢复内置；删除或恢复只改变模板资料。改变 kind 需要创建另一份模板，不能在已有条目上换执行类型。

施加表单的行为说明代入当前填写的参数，并随输入更新。例如间隔填写 300 时，说明显示 300 秒。预览先翻译模板说明，再把参数值作为纯文本插入；空参数保留引用以提示尚未填写。模板编辑器继续显示参数引用，施加预览不改写模板正文或已保存的默认值。

## 模板商店

商店弹层在同一视口中保持固定宽高，搜索、切换分组、打开或切换条目详情均不改变外框尺寸；网格卡片使用统一宽高，长标题截断后在详情中完整显示，长说明在详情区内部滚动。小屏幕按视口收束外框，详情与列表切换时仍保持尺寸稳定。

模板商店由工具箱抽屉顶部的商店图标打开，以 `PortalOverlay` 轻量弹层承载，不单列全站页面或顶部导航入口。样式表 `template_store.css` 独立维护，弹层根节点带 `data-store-skin="default"`，保留替换商店主题皮肤（如像素风商店界面）的扩展点。

弹层顶栏提供搜索框（匹配标题、说明与发布者）和分组切换：全部、职责（`duty`，不新建 Resident 的 `structure`）、角色（`role`）、组织（`organization`，`familize` 及新建／Fork Resident 的 `structure`）、交办（`task`，对应 `prompt`、`explore`、`script`）。卡片网格展示与工具箱同构的静态缩略图、标题、发布者、版本号及当前用户的状态标签（本人发布、已安装、可更新、已改本地）；右侧详情区展示完整说明、版本说明、参数列表，以及施加该模板会调用的 HATG 指令标签（`instructions_used`，解析模块动作与内嵌 Effect DSL 调用）。在详情区可直接安装、更新、下架，或在模板工坊中打开查看（已安装时打开本地副本，未安装时打开商店快照预览）。

发布与安装以快照隔离个人编辑与全站共享：

- **发布与新版本**：本人创建的已保存非内置模板可发布到商店（对“公共内容”持有管理员权限的调用者也可发布 Resident 自建源模板），可附一句 `release_note`。首次发布分配稳定的 `store-<12位小写十六进制>`、记录源模板创建者为 `publisher` 并保存版本 1 快照；之后源模板在本地的修改不会自动改动商店条目，再次发布才递增商店 `version`、追加 `versions` 历史元信息并刷新快照，曾下架的条目同步恢复上架。
- **安装与更新冲突处理**：安装把当前上架快照复制为调用者名下的个人模板，记录 `installed_from_store_id`、`installed_store_version` 与 `installed_store_hash`。源条目发布新版本后，若本地副本的内容哈希仍等于 `installed_store_hash`（未做本地修改），界面可以直接调用 `UpdateInstalledTemplate` 原地覆盖并保留 `template_id`；若本地已修改（`locally_modified` 为真），界面让用户选择“覆盖更新”（`UpdateInstalledTemplate`，用商店新版覆盖当前模板）或“保留本地修改并另存新版”（`InstallStoreTemplateAsNew`，解除旧模板的商店关联以保留本地改动，同时新建一份跟踪商店新版的模板）。
- **下架**：发布者本人或公共内容管理员可下架条目。下架后 `active` 置为 `false`，商店列表不再返回该条目；其他用户已安装进个人工具箱的副本继续保留。

职责实例可通过 Resident Menu 的“打开详情”或 Function Block 的“在工坊中编辑”进入同一工坊组件，资源身份为 `{lineage_id,function_block_id}`，入口 URL 为 `/lineage?lineage=<id>&view=hatg&duty=<id>`。直接拥有的组件、连线和职责记忆进入本地草稿，外部引用只读；Resident 节点配置与嵌套职责在后续角色／组织层处理。保存调用带 `expected_version` 的 ApplyLineageChanges，先用 `GetLineageChangesPreview` 展示同一请求的差异，再由用户确认提交。冲突保留草稿，重新载入需确认丢弃。助手草稿携带 Lineage、职责 ID、revision；每张卡片使用独立草稿路径，加载时只做校验，不直接保存。

结构 body 可选 `duty:{description,category,memory:{level,prompt}}`，只保存职责定义，不保存 holder_id；须与 target 空位和 function_block:true 同用。施加到目标 Resident 时按原记忆层级建立职责，纯提示词也可建立没有程序元素的职责块。从单条职责另存模板保留这些字段，持有者转换为 target；组织持有的纯 Effect 链可保存为结构模板。包含 Resident 或嵌套职责的抽取留给角色／组织模板；无法用现有 match 关系解析的外部引用拒绝导出，不把当前实例 ID 固化成模板。

## 指令一览

| 指令 | 改变状态 | 说明 | 默认方案要求 |
| --- | --- | --- | --- |
| `ListTemplates` | 否 | 列出共享模板与模块描述，可按施加目标过滤。 | 对“共享”有 @viewer |
| `GetTemplate` | 否 | 读取一份模板、行为预览与编辑字段。 | 对“共享”有 @viewer |
| `CreateTemplate` | 是 | 新建模板；from_selection 从选区生成结构模板。 | 对“公共内容”有 @contributor；对 `from_selection.lineage_id` 有 @viewer |
| `UpdateTemplate` | 是 | 修改模板并保留已有 Function Block。 | 对“公共内容”有 @contributor |
| `DeleteTemplate` | 是 | 删除模板，保留已经施加的结果。 | 对“公共内容”有 @admin |
| `RestoreTemplate` | 是 | 从代码恢复内置模板，包括已删除的内置条目。 | 对“公共内容”有 @contributor |
| `ApplyTemplate` | 是 | 在指定 Lineage 上向目标施加模板。预览使用只读指令 `GetTemplateApplyPreview`。 | 对 `lineage_id` 有 @contributor |
| `ListTemplateStore` | 否 | 浏览已上架的模板快照及当前调用者的安装状态。 | 对“公共内容”有 @viewer |
| `PublishTemplate` | 是 | 发布本人创建的非内置模板快照，公共内容管理员也可发布 Resident 自建源模板；再次发布递增商店版本并恢复上架。 | 对“公共内容”有 @contributor |
| `InstallStoreTemplate` | 是 | 将上架快照安装到个人工具箱；已安装时返回现有副本。 | 对“公共内容”有 @contributor |
| `UpdateInstalledTemplate` | 是 | 用商店当前快照原地覆盖已安装的模板，保留模板 ID。 | 对“公共内容”有 @contributor |
| `InstallStoreTemplateAsNew` | 是 | 解除已安装副本与商店的关联以保留本地修改，并另装跟踪商店新版的模板。 | 对“公共内容”有 @contributor |
| `UnpublishTemplate` | 是 | 下架商店条目，保留各用户已安装的副本。 | 对“公共内容”有 @contributor |
| `ConfirmTemplateScript` | 是 | 由指定确认人采纳模板中 Effect 的候选脚本，须携带模板 expected_version。 | 对“公共内容”有 @contributor |
| `CancelTemplateScriptDraft` | 是 | 由确认人或发起者撤销模板中 Effect 的候选脚本，须携带模板 expected_version。 | 对“公共内容”有 @contributor |
| `GetTemplateStoreItem` | 否 | 读取已上架的单个模板及当前调用者的安装状态。 | 对“公共内容”有 @viewer |
| `GetTemplateCreatePreview` | 否 | 校验新模板并返回规范结果。 | 对“公共内容”有 @contributor；对 `from_selection.lineage_id` 有 @viewer |
| `GetTemplateUpdatePreview` | 否 | 预览修改后的模板与行为。 | 对“公共内容”有 @contributor |
| `GetTemplateApplyPreview` | 否 | 预览结构模板的匹配和改动。 | 对 `lineage_id` 有 @contributor |

## 参数名契约

以下参数位于调用的 arguments 内；通用调用信封、幂等键和执行回执遵守 HATG ISA 公共契约。创建、更新与施加分别有独立预览入口。模板版本是内容审计版本，模板指令没有另行声明模板专用的 expected_version 参数。

| 指令名 | arguments 参数名 |
| --- | --- |
| `ListTemplates` | `target_kind` |
| `GetTemplate` | `template_id` |
| `CreateTemplate` | `template`、`from_selection` |
| `UpdateTemplate` | `template_id`、`template`、`kind`、`category`、`title`、`description`、`targets`、`parameters`、`body` |
| `DeleteTemplate` | `template_id`、`confirmed_reference_ids` |
| `RestoreTemplate` | `template_id` |
| `ApplyTemplate` | `lineage_id`、`template_id`、`target`、`parameters`、`title`、`resident_settings` |
| `ListTemplateStore` | `search`、`group` |
| `PublishTemplate` | `template_id`、`release_note` |
| `InstallStoreTemplate` | `store_id` |
| `UpdateInstalledTemplate` | `store_id`、`target_template_id` |
| `InstallStoreTemplateAsNew` | `store_id`、`target_template_id` |
| `UnpublishTemplate` | `store_id` |
| `ConfirmTemplateScript` | `template_id`、`effect_id`、`draft_hash` |
| `CancelTemplateScriptDraft` | `template_id`、`effect_id`、`draft_hash` |
| `GetTemplateStoreItem` | `store_id` |
| `GetTemplateCreatePreview` | `template`、`from_selection` |
| `GetTemplateUpdatePreview` | `template_id`、`template`、`kind`、`category`、`title`、`description`、`targets`、`parameters`、`body` |
| `GetTemplateApplyPreview` | `lineage_id`、`template_id`、`target`、`parameters`、`title`、`resident_settings` |

### ListTemplates

参数：可选 `target_kind`，取 resident、selection、canvas。不传时列出全部模板。

结果：`{templates, kinds}`。templates 的每项是完整模板，附带 behavior 与 editor；kinds 的每项为 `{key, title, targets, editor}`，供界面发现已登记模块。target_kind 只过滤模板列表，不改变模块目录。

### GetTemplate

参数：必填 `template_id`。

结果：`{template}`，包含存储字段、`behavior: {steps, persistent, roles?}` 与 `editor`。不存在的模板返回未找到错误，不把已删除的内置条目自动装回。

### CreateTemplate

参数：可选 `template`、`from_selection`。未提供 from_selection 时，template 至少给出合法 kind、title 与该模块所需 body；category、targets、parameters 等按通用与模块规则补齐。

`from_selection` 形如 `{lineage_id, element_ids, rewrite?}`；`rewrite: true` 把选区作为已有结构生成改写模板，规则见“改写已有结构”。直接保存一个 Function Block 可以提交 `{from_selection: {lineage_id, element_ids: [function_block_id]}, template: {title: "我的模板"}}`。title 放在同级 template 内；from_selection 本身只描述来源。需要时 template 的内容字段覆盖抽取的默认内容。

结果：`{template}`。正常创建分配新的 template_id，保存 version 与审计，再附加行为和编辑器描述。`GetTemplateCreatePreview` 只返回规范化内容与行为预览，不保存条目、不分配正式模板 ID；from_selection 仍会读取选区。施加目标、Provider 可用性等运行条件由 ApplyTemplate 校验。

### UpdateTemplate

参数：必填 `template_id`；变更可放入 `template` 对象，也可使用同级 `kind`、`category`、`title`、`description`、`targets`、`parameters`、`body`。两种写法同时出现时，同级字段优先。

变更按内容字段替换；body、parameters 等字段不是局部路径补丁。kind 只能保持原值，未知内容字段被拒绝。正常更新递增 version，保留创建审计并更新修改审计。

结果：`{template}`。`GetTemplateUpdatePreview` 返回合并后的规范内容、行为预览与编辑描述，模板存储和版本保持不变。任何更新都不升级或重建已有 Function Block。

### DeleteTemplate

必填参数为 `template_id`。存在引用时，调用者还须使用 `confirmed_reference_ids` 确认引用方的完整 ID 列表。

结果：`{template_id}`。删除模板记录，不删除任何已施加元素。内置模板的安装记录保留，自动刷新不会重新安装它；不存在的 ID 返回未找到错误。

### RestoreTemplate

参数：必填 `template_id`，必须对应代码中的内置模板。

结果：`{template}`，包含恢复后的正文、内置来源、版本审计、行为与编辑描述。条目已删除时也可用该固定 ID 恢复。自定义模板或不属于代码内置集合的 ID 被拒绝。

### ApplyTemplate

必填参数为 `lineage_id`、`template_id` 和 `target`。可选的 `parameters` 将模板参数名映射到实际值，`title` 默认为模板标题，`resident_settings` 按模块角色 key 指定新建 Resident 的 Provider、账号和运行设置。

结果固定包含：

```json
{
  "function_block_ids": [],
  "created": {"resident_ids": [], "component_ids": [], "wire_ids": []},
  "delivered": [],
  "trigger_path_ids": [],
  "summary": "施加结果说明"
}
```

`function_block_ids` 列出本次新建的块；created 只列新建元素，不重复列入既有目标或 Family 成员；delivered 中每项含 resident_id 与 message_id；trigger_path_ids 汇总本次施加产生的 Trigger Path ID；summary 是用户可读结果。模块可以补充其专有结果，例如脚本 output、探索者与候选信息、Family 的角色与成员信息；结构模板另返回 `deleted_ids` 与 `updated_ids`，列出本次删除（含连带删除的连线）和修改的已有元素。没有某类结果时保留空数组。

`GetTemplateApplyPreview` 只适用于结构模板，其他模块返回错误。它不创建、不修改任何元素，在统一字段之外返回 `preview`，每个目标一项：

```json
{
  "target_resident_id": "resident_…",
  "found": [{"id": "…", "kind": "event", "title": "…", "key": "in", "op": "keep"}],
  "removed": [{"id": "…", "kind": "…", "title": "…"}],
  "updated": [{"id": "…", "kind": "…", "title": "…"}],
  "ambiguous": [{"key": "in", "candidates": [{"id": "…", "kind": "event", "title": "…"}]}],
  "created": {"roles": 1, "components": 0, "wires": 2},
  "error": ""
}
```

`removed` 包含连带删除的连线；`ambiguous` 列出仍需选定的 key 与候选；没有标签的连线以“来源标题 → 目标标题”作为 title，便于区分候选；某个目标找不到已有元素时，`error` 给出原因，其他目标照常预览。模板编辑时的正文预览仍通过 `GetTemplateCreatePreview` 或 `GetTemplateUpdatePreview` 完成。


### ListTemplateStore

参数：可选 `search`（匹配标题、说明、发布者）、`group`（`duty`、`role`、`organization`、`task`）。

结果：`{items}`。仅返回 `active` 为真的上架条目，每项包含快照正文、`behavior`、`editor`、`group`、`instructions_used`、版本历史 `versions`，以及相对于当前调用者的 `is_publisher`、`can_unpublish`、`source_available`、`installed_template_id`、`installed_version`、`has_update` 与 `locally_modified`。

精确读取一个上架条目用 `GetTemplateStoreItem(store_id)`。

### PublishTemplate

参数：必填 `template_id`（调用者本人创建的非内置模板，或由对“公共内容”具有 `@admin` 权限的调用者发布的 Resident 自建源模板，不含商店安装副本；人类个人模板仅本人可发布）；可选 `release_note`。

结果：`{item, template}`。首次发布生成 `store_id` 与版本 1 快照；同一 `template_id` 再次发布复用原 `store_id`、递增商店 `version`、追加 `versions` 记录并将 `active` 设为 `true`。同时返回附带最新 `published_store` 摘要的源 `template`。

### InstallStoreTemplate

参数：必填 `store_id`。结果：`{template}`。把当前上架快照复制为调用者名下的个人模板，记录 `installed_from_store_id`、`installed_store_version` 与内容哈希 `installed_store_hash`。调用者已经从这个商店条目安装过模板时，不做任何修改，幂等返回现有副本；有新版本时用 `UpdateInstalledTemplate` 或 `InstallStoreTemplateAsNew`。

### UpdateInstalledTemplate

参数：必填 `store_id`、`target_template_id`（本人从该商店条目安装的模板 ID）。结果：`{template}`。用商店当前快照原地覆盖这个模板并保留 `template_id`，同时更新安装来源版本与哈希。本地副本已修改（`locally_modified` 为真）时同样覆盖，本地改动丢失，是否覆盖由调用方先让用户确认。

### InstallStoreTemplateAsNew

参数：必填 `store_id`、`target_template_id`。结果：`{template, detached_template_id}`。清空旧副本的安装关联以保留本地改动，在 `detached_template_id` 返回其 ID，同时新建一份跟踪商店新版的模板。

### UnpublishTemplate

参数：必填 `store_id`。仅该条目 `publisher` 或对“公共内容”具有 `@admin` 权限的调用者可执行。

结果：`{store_id, active: false}`。条目下架后不再出现在 `ListTemplateStore` 中，已安装到各用户工具箱的副本保持不变。

## 结构模板的 Resident 设置归属

结构模板可保存角色的执行设置与 Society 汇报策略，但施加时不把 `reporting` 作为 Execution 的创建参数。执行字段继续交正式 Resident 创建入口；汇报字段先按同一设置契约校验，再由 Society 的正式运行设置入口按本次真实调用者与目标权限保存，不借模板创建者或 User 身份。后续配置失败时清理本次新建角色并传播失败，不能把半配置角色当作模板成功结果。模板、Fork 的既有失败清理路径保持一致；设置字段的具体语义与应用时机沿各自 owner 的现行合同。

### Effect 描述与版本确认

Effect 的运行版本保存在 config.script / endpoints；待编写、待确认版本保存在 config.script_draft：description、script、endpoints、requested_by、confirm_by、hash。发起者和内容 hash 由服务端写入，确认人默认是发起者，已有草稿只有发起者可换确认人。工坊的描述、确认人和候选脚本编辑保存到草稿；助手只交回候选内容，不替用户确认。保存候选不改变运行脚本，新建的候选 Effect 运行脚本为空，不能执行；已有 Effect 继续运行原脚本。

实例变更用 `ConfirmComponentScript` 或 `CancelComponentScriptDraft`，传 `lineage_id`、`effect_id`、`draft_hash`。模板变更用 `ConfirmTemplateScript` 或 `CancelTemplateScriptDraft`，传 `template_id`、`effect_id`、`draft_hash`。确认和取消分别检查各自的权限。调用携带读取所属资源时的 `expected_version`（Lineage revision 或模板 version）。实例 effect_id 是组件 ID，模板中是组件 key。版本或 hash 不符时拒绝；确认只允许指定确认人，取消允许发起者或确认人，且均须具备对应资源写权限。确认先复用 Effect DSL 校验，空脚本、无效指令和参数不晋升；成功原子替换运行 script/endpoints 并清除草稿。取消只清除草稿，保留原运行版本。调用记录保留操作者和确认内容 hash。

进入此流程后 script_review_required 为 true；同一 Effect 后续修改运行脚本必须再走候选与确认，不能删除标记或草稿绕过确认。既有未进入流程的直接脚本编辑保持兼容。候选字段不进入运行计划，不改变现行执行契约；失败通知收件人仍独立配置。含待确认草稿的模板不可发布商店；确认后可发布、安装并施加，模板和已施加实例仍各自独立。


## Family 回顾职责配方

周期组织回顾与 Steward 的 review 共用同一职责模板 ID，采用结构模板的组织相对绑定，施加时从普通 Family 的 Steward 解析组织。相同职责实例互斥。

`GetTemplateApplyPreview` 使用同一安装及图校验路径，不改变定义。首次施加接管原回顾结构，后续撤下、再安装沿用职责生命周期；持久的 independent_duties 标记阻止 Family 同步重新生成。共享成员完成事件仍属 Family，职责工坊可编辑自己的组件与连线。既有任务的原请求身份、业务活动及空闲门控不变。

从选区另存回顾职责时生成结构模板。工坊支持修改参数、指南和触发提示词，另存、发布和安装。导出校验保留，无法表达的实例自定义结构明确拒绝。

## Router／Steward 角色样例与 Family 引用

role 模板是单一 Resident 的可模板化配置、分层记忆和职责组合，不是 structure.roles 绑定声明。首批内置 Router 与 Steward 在共用目录的角色组；body 包含 role_key、resident（provider／account／settings）、memories（唯一 key、level、prompt）、duties（唯一 key、title、guide、prompt）及显式外部 bindings（Family、门面、名册、同伴、共享 member_done）。不携带会话、执行、账本、凭证或权限。角色可在工坊独立查看、Save As 编辑；未绑定所属 Family 不运行。

Family 配方 role_templates 按角色键引用同一模板 ID；新组装解析版本并安装实际角色框及职责框，源模板更新不自动修改实例。family.router／steward 仍是绑定唯一真值，role_bindings 指向对应实例；角色框恰好包含该 Resident。配置只用于新节点初始化；对已有 Resident 施加角色不静默覆盖后端，模板含后端改动时明确要求经节点设置处理。未绑定、类型冲突或重复安装明确拒绝。内置 Family 配方按当前角色引用登记，个人助手沿原生命周期。

角色源版本记录于角色及每条职责来源；实际指南只归职责的按需记忆，触发提示词只归职责参数，工作指南文件是这些记录的投影。ApplyLineageChanges 的 duty_changes 对 Family 角色职责支持 task_prompt，保留 ${facts} 并仅允许 facts、guide_path、guide_version。工坊原子预览／保存、冲突检查和草稿历史沿用同一职责责任方。

职责的定义、命名（中文“职责”，键名 `duty`）、拆分粒度与 Family 逐条拆解以 decision_13725a7900f6 为准。Router 拥有 1 条 route 职责，包含门面收到消息事件、平台直达快速路径、调用其 Resident 的选人结构与指南及转交所选成员。Steward 拥有 queue、summary、review、organization、info_forward、recruit、route_review、recovery 共 8 条职责（承接成员额度不足时的换号与接单恢复由平台负责）：organization 只承接 Family 初始化与名册变化，门面转来的告知由 info_forward 承接，发给 Steward 的投递都须对应一条职责，不以 organization 作兜底；recruit／route_review 是交接自 route 的消息型职责，引用 Family 单份 relay，不另造 Event 或投递。摘要登记提醒（成员完成事件→检查摘要）是 Family 持有的组织职责（Router／Steward 的接单恢复由平台负责），在组织菜单与组织图中逐条呈现，不归入 Steward。周边触发／Effect／连线按职责真实归属收拢；member_done、名册、门面、原请求转交账本和平台公共接口作为共享接口留在 Family。角色和职责的折叠只改变图呈现，工坊可展开实际组成与灰显外部引用。

名册同步仅刷新显式 Family 引用，保留用户编辑的事件参数、脚本确认和内部连线。已撤职责及单独删除的结构不自动重建；显式 ApplyTemplate 可从角色源重装缺失职责，复用原 Resident，不覆盖其他职责／记忆。周期回顾与独立回顾安装互斥，撤下后可显式重装，共享完成事件仍单份。角色整体撤除使用 Unfamilize／DeleteFamily 的停止与在途任务检查，通用删除／拆框不能绕过。已受理任务继续由原冻结意图和原请求生命周期负责，本地撤销不撤销服务端投递。

Router／Steward 接口保持原协议：target 仅本层直属成员或本 Family Steward，嵌套 Family 经门面；输出 target／confidence／scope／continue_previous 或 disposition:notice。忙碌不等于缺口；缺口由 Steward 复核后调用 RelayRequest、失败未转交的请求用 RequeueMessage 重开、必要改派 ReassignRequest 与完成归档 ResolveRelayedRequest 各保留原意义与理由。低置信复核可能已转交，不能重复 relay。原请求、角色任务、成员副本 ID 不混用；取消不复活，重复重试保持原 ID，冻结唯一上一轮、缺失 null 与按需 GetRelayContext 均不变。角色名称不授予权限，不开启 Router／Steward 逐轮摘要任务。

### 工坊模板上下文、外部绑定与唯一 Family（2026-11-26）

工坊相机沿用 Portal 控制器，提供放大、缩小、比例、100%、适配、平移和滚轮。相机、悬停摘要、菜单、职责局部图和展开属于组件视图，不改变正文、dirty、内容历史或 revision；节点持久位置仍为编辑。各面板草稿和相机独立，空白新稿保持空白。

职责层呈现真实原语及连线；角色/组织层以模板实际拥有的 Resident 和必需接口呈现，内部职责由 Resident Menu 逐项进入局部图。单角色展开后，在图上该 Resident 边界提供收起控件；Menu 的展开／收起文案和状态来自同一面板展开集合。工具栏支持全部展开／全部收起，并以 mixed 状态反映部分展开。角色之间和多面板互不串状态；展开、收起、局部图与相机都只是视图，不 dirty、不进入正文历史。菜单适配当前模板草稿，名称、指南、触发提示词、分层记忆和节点配置沿现有 schema 编辑并进入同一 Undo/Redo/Save/Save As 链；无效 JSON 保留和保护。模板上下文不实例化 live Resident 控制器、不伪造 ID 查询状态、设置或注入预览；会话、运行、Mailbox 与 Harness 禁用。结构配方的拓扑写入能力仍由既有契约决定。每条职责以原可编辑 title 为唯一的一句话说明，描述起因、行动与结果；Router 默认为“门面收到消息后，将消息路由到最合适的成员处”，Steward 逐条按真实行为补齐，Event 短标题仍描述事件。仅更新未定制的内置默认，不猜测重写自定义文字。Resident 悬停和键盘焦点自动展示全部实际职责的一条一句有序清单，过长可滚动，空职责诚实显示空态；鼠标可移入卡片，触屏及菜单有等价入口。清单、Menu、当前草稿与撤销重做同源，不请求虚构 live 数据、不抢节点拖动或双击，多面板隔离。

组织对角色保持源引用。菜单显示职责和记忆来源；修改共享角色经未保存保护进入源模板，或显式另存并改引用。Family Save 不暗中保存角色来源。Router 视图使用 Family 的真实 facade_inbox、router Effect、Router Resident、relay 和 route_relay，按门面事件→Router 选人／直达→转交成员集合呈现。relay 与 route_relay 在展示归属上纳入 Router 路由职责，运行所有权、ID、脚本及单份共享结构保持。Effect 中 DeliverMessage／RelayRequest 等动作以 presentation.interactions 展示为有用途标签的关系，不写入 program.wires，也不构造可执行连线。默认收起视图显示门面单绑定、Router、成员集合，Steward 是有招募／路由复核用途的外部接收方；未用 family／member_done 不补圈。展开时独立显示真实事件节点“门面收到消息”（facade_inbox，resident.message_received），由门面单绑定虚线圈经 watch 关系指向事件，再由原 route 连线进入 Family Router Effect，继续呈现 Router Resident、转交所选成员 Effect 和成员集合。watch 仅为订阅用途的展示关系，不增加运行连线；收起时事件继续归并门面，保持原收起视图与 Family 安装布局。展开显示真实两段 Effect 和中间 Router Resident，支持单角色再收起。预览中的 body.presentation 是派生的归属/绑定/局部图元数据，不是一份独立可写正文，也不改变编译或投递。Router Effect 的 route 调用参数必须包含同一 Family 的 steward，供直达目标不可用分支使用；新建、既有角色职责 reconcile 及既有标准定义归一都补齐缺失项，保留既有 ID、脚本和自定义值，不重建已撤下结构。空的旧绑定会导致 DeliverMessage 的 resident_id 为空并被正式指令拒绝；修复只补参数，不改变原请求、取消、续谈、权限或幂等协议。

外部虚线圈仅投影模板完整组件／职责实际监听、作用或执行配置显式引用的接口，穿透收起职责和组合；每个可见接口保留使用组件与路径依据，不以 bindings 配置项存在或提示词中提及为依据。未使用安装上下文保留配置但不补节点／假连线，Router 未消费的 member_done 不显示，Steward 的共享事件消费仍保留。真实使用而尚未绑定的端口仍显示，集合保持单个集合端点。目标、成员集合、peer、所属 Family 与共享对象保留稳定 key、类型、方向、单/多和必需性；纯执行参数引用明确标为 reference，不伪称监听输入；不伪装为自有 Resident 或 Lineage Leader。外部占位打开绑定信息；只有实际拥有的 Resident 打开模板 Menu。预览、局部图及拖放共用投影/布局，职责拖出保留原语，角色/组织默认收起。可见目标锚点经同一相机吸附已有 Resident；集合映射真实选择，不创建伪成员；取消无副作用。Family 正式落地位置从同一角色组合投影推导。

按 ET 开发阶段原位更新原则，当前唯一正式 Family 沿用 builtin_key=family 资源身份，直接更新为 Router/Steward 同源组合。删除本轮 family_roles 后备正文与默认选择/兼容入口；ListTemplates 不隐藏第二份，数据库实际只保留现行内置定义。仅针对该后备来源声明一次身份归一，已有工坊旧定位读取现行 ID 后写回组件资源；模板正文中的精确旧引用同步为现行 ID。不保留旧正文、旧配方或平行实现。明确另存与不同用途模板仍独立，不按名字合并。

运行中的 Family、Resident、职责、请求与版本冻结不迁移、不删除重建；个人助手会话域、Effect 确认、权限及原请求/取消/续谈/恢复幂等协议保持现行契约。商店快照不变，不代用户上架业务内容。

## 职责、视图状态与界面交互

Steward 的 organization 仅接 Family 初始化与名册变化。门面告知独立进入 info_forward：“门面收到告知时，判断它与哪些成员有关，只向这些成员定向转告”。投递须显式选择职责，无法归类时报错，不以 organization 兜底。Steward 原资源保留 queue、summary、review、organization、info_forward、recruit、route_review、recovery 八条职责（额度处理已移交平台）；已有 Family 按原身份对账补入 info_forward，保留已编辑的 organization 指南和提示词，已撤下的新职责不重建。默认指南只按已发布默认值指纹更新，角色原来源版本继续冻结；新增声明另记来源摘要。

成员摘要登记提醒属于组织职责（Router／Steward 的接单恢复由平台负责，不作为职责），组织菜单分角色、组织职责和共享接口；Steward 的摘要归纳通过带用途的交接关系引用组织检查，不把检查再复制为角色运行正文。每条职责显示事件、定时、条件、职责交接或收到告知等触发方式；跨职责关系标明用途。运行中的 Family 不重建，除上述职责拆分外保留原脚本、连线、Resident 身份及请求／取消／续谈／权限／幂等协议。

角色和组织配方图的拖动、展开与相机属于每个面板、每个编辑资源的持久视图状态；重绘、选中、Menu、隐藏恢复及整页刷新保持位置，不进入模板正文、dirty 或 Undo。结构／职责模板的节点位置写入 body.layout，是可撤销的正文编辑。“整理”复用 HATG 分层布局：结构模板产生一步正文历史，配方图重置视图位置。适配保留约 60% 的可读下限；较大结构以主链为中心并可平移浏览。绑定在外侧，同名事件按来源区分；按钮缩放以可用视口中心为锚点。工具箱拖入组合整体避让已有节点。

工坊图标聚焦已有工坊；只有“新建模板”明确新开空白稿。列表／JSON 切换不把未填写的默认字段写入正文；实际编辑、无效草稿和助手新修改仍受保护。原语条仅在结构图视图出现。空白无内容的新稿不启用 Save；填写内容后沿既有校验及保存边界操作。标题保持在顶栏，信息卡不移动标题控件；时间参数使用 time 类型，数字参数引用保持为引用。菜单、检查器、工具提示、商店详情和助手入口遵循组件边界及 Portal 主题，窄屏保存可达。

商店下架权限为发布者或对公共内容有 @admin 的调用者；不能用“非发布者”推断“无管理员权限”。方案若授予全员公共内容管理权，一般用户同样具有该操作；收窄方案中没有对应权限者不显示下架。发布者显示公开名称，ID 继续作为协议归属；搜索无匹配与空分组分别提示，分组显示数量，详情区标注版本说明／模板说明并显示当前选中卡片。

内置定义不等于当前目录可见数量。revision_return 仍是代码定义的“修订回流”模板；用户删除后安装账本保留，普通刷新不自动重建，只有明确 RestoreTemplate 才恢复。不得为消除目录差异擅自恢复已删除条目。

## 职责模板引用与单条 HATG 视图的实现契约

组织相对职责使用带 `body.duty`、`body.organization` 的 `structure`。职责自身保存标题、指南记忆、带 `${facts}` 的触发提示词、可执行原语和参数。绑定包括持有者、组织内相对 Resident 或成员集合、共享对象及跨职责元素。跨职责元素记录持有角色、职责 key 和元素 key，Family 预览与组装验证对象实际存在。成员集合只在应用时解析实际名册。周期组织回顾沿用原 ID，与 Steward 的 review 同源。

角色正文仅保留 Resident 配置、分层记忆和有序职责模板 ID；Family 分别引用角色和组织职责，并可按职责覆写参数。Family 按已保存的职责引用解析来源；目录读取和结构同步保留现有身份、用户编写的运行原语与指南。Router Effect 的交接声明指向 Steward 的招募、额度复核或路由复核，接收职责持有自己的指南和触发提示词。缺少接收职责时，预览和组装明确报错。

工坊默认把内部原语收进真实持有者。悬停或用键盘聚焦角色后可进入单条职责 HATG 图，路径支持返回、上一条和下一条。交接以实际 Effect 或门面转告入口到接收者的作用线表示，按当前职责呈现外部引用。单条图保存独立相机与整理状态，适配保留 60% 下限。缩放、导航与整理配方视图不写入模板正文。

从角色或 Family 打开的职责使用源模板编辑器。另存并替换引用逐级更新当前路径；内置或他人模板复制为个人可编辑模板。删除存在引用的源模板须确认引用方 ID，已有 Function Block 保留。商店角色快照内含职责快照；安装在一个事务内改写为个人职责 ID，同一商店职责及版本的已有安装会复用。角色预览可直接安装整组，再编辑个人副本。

## 更新（2026-11-30）：模板只作用于普通 Resident、原语条与视图按钮

这一节记录已确认的设计更新，依据是 decision_13725a7900f6 的“原语收敛与模板的施加对象”。本条目前文仍保留更新前的写法，凡是与本节冲突的地方，以本节为准；实现完成并验收后，再把前文整体改写为新写法。

**模板只作用于普通 Resident。** 结构模板的角色来源只保留 `from: target`（施加时选择的目标 Resident）和 `from: new`（新建 Resident）。施加到哪个 Resident 由施加的人决定，Lineage Leader 不进入模板契约。受影响的前文内容：
- “structure”一节中的 `from: lineage_leader` 与 `from: fork`。
- “Fork 与起始设置”中结构模板的 Fork 角色链；探索模块从目标 Fork 探索者的规则保留。
- “改写已有结构”整节，以及 body 的 `match`、`{{match.*}}` 引用、`from_selection.rewrite`、`match_choices`、`GetTemplateApplyPreview` 的 found／removed／updated／ambiguous，还有工坊“已有元素”节点、列表页和画布选区上的“做成改写模板”入口。
- 内置模板表中的 Leader Pulse：改为“定期检查进展”（progress_check），这是一项职责模板，作用于施加时选择的目标 Resident，按 interval_seconds 投递 prompt，可以施加到任何 Resident，包括担任 Leader 的 Resident。
- `targets` 的自动计算：有 `from: target` 角色时为 resident，否则为 canvas。

**原语条与检查器。** 工坊原语条只有一组：Resident、Event、Effect、Seed、黑板。Resident 按钮展开后选择“新建 Resident”或“目标 Resident（留空，施加时绑定）”，检查器中可以切换来源；拖放默认新建。循环、Filter、Selector、Reducer 不再作为组件加入。检查器在执行节点上编辑输入端口“任一到达／全部到齐才做”和输出端口“全部送出／由节点挑选”，在触发线上编辑阀门条件、次数上限（按每次触发来源计数）及达到上限后的去向。内置“循环评审”在评审选择“完成”输出，或回流线达到次数上限时结束循环。运行时规则见 decision_4adcc1ff2f2c 的同日更新。

**视图按钮。** 工坊顶栏的视图切换是一个按钮，固定显示“视图”（英文界面为 View）；展开后列出图、列表、JSON，并高亮当前视图。切换视图不算作修改。
## 更新（2026-12-01）：职责存回角色、统一模板信息卡、交办与 Seed

本节记录已确认的设计更新，依据为 decision_13725a7900f6 同日更新节。与前文“职责模板引用与单条 HATG 视图的实现契约”、模板目录分组及探索模块冲突时，以本节为准；ET 同意后再整体改写前文。

**角色的职责存在角色里。** 角色模板的 `duties[]` 保存每条职责的完整内容（一句话描述、结构、指南记忆、触发提示词、参数、绑定空位），组织模板同样保存自己持有的组织职责；组织仍按 ID 引用角色。Router、Steward、Family 的职责不在工具箱“职责”栏单独出现，原周期组织回顾也并回 Steward。打开角色里的一条职责时，顶部提供“保存为独立职责”（在信息卡里叫“固定到工具箱”）：复制出一份归调用者所有的职责模板，出现在“职责”栏，并记录它来自哪个角色的哪条职责；之后两边各自修改，互不同步。职责之间的元素引用与交接、组织参数下传、单条职责 HATG 视图和路径导航保持不变，依赖方与被依赖方都在同一角色或组织之内解析。运行中的 Family 不重建，同样输入下运行正文不变。

**模板信息卡统一为四块。** 职责、角色、组织、交办的信息卡都按同一结构呈现：
1. 头部：名称、类型、一句话说明、来源与版本。
2. 组成：职责写触发、行动、结果三行和用到的外部接口；角色逐条列出职责（一句话加触发方式），每条可以打开图、固定到工具箱、上移或下移、撤下；组织先列角色（可展开其职责，操作相同），再列组织职责和共享接口。
3. 参数：只列施加时需要填写的参数，用可读名称和类型。
4. 施加后会做什么：代入参数后的白话说明，不出现 `{{param}}` 或内部术语。
Save、Save As、发布仍在顶栏。信息卡里的修改与图、Menu、JSON 共用同一份草稿和撤销历史。

**交办只放可复用的 prompt；扩展想法与扩展方案归入 Seed。** 交办模板拖到聊天输入框或 Resident 上，补齐中括号内容后发送，不建立任何图结构。扩展想法、扩展方案做的事就是 Seed：从一个 Resident 生成若干候选，保留来源。它们不再作为模板出现在工具箱，改为 Seed 原语的生成预设：插入 Seed 并连到一个 Resident 时，选择“想法”或“方案”、填写数量和任务说明，平台按现有方式派出探索者并产生候选 Seed。没有模板在用的脚本类交办取消；需要“点一下执行一段指令”的，用带手动触发事件的职责模板表达。

角色和组织在 `body.duties` 中按顺序保存 `{key, title, parameters, body}`。施加的职责实例在 `duty.parameters.source` 记录持有模板 ID、版本和 `duty_key`。固定生成的个人结构模板在 `body.source_duty` 记录这三个字段。组织仍以 `role_templates` 引用角色。Seed 检查器从已连接的候选来源 Resident 生成候选，调用 `GenerateSeedCandidates(lineage_id, seed_id, preset, count, task)`，其中 `preset` 为 `idea` 或 `plan`，数量为 1 到 12。

## 更新（2026-12-02）：工坊流控栏、全界面工具栏、黑板与判断节点样式、图例与交办弹卡

本节记录已确认的设计更新，依据 decision_13725a7900f6 同日更新节，落地任务见 plan_77bc20604d07。与前文“原语条只有一组”“原语条仅在结构图视图出现”“Agent Loop 在组织分组”“选中交办切换整页编辑器”冲突时，以本节为准；整体改写前文前保留原文。

1. **工具栏常驻与“流控”分栏**：工坊顶部工具栏分为“原语”（Resident、Event、Effect、Seed、黑板）与“流控”（Filter、Selector、Reducer、Loop）两栏，在职责、角色、组织及列表／JSON 视图下均常驻显示。本人可编辑副本在结构图及角色／组织内嵌职责单图中可直接插入，在角色／组织总览图中拖入或点击可基于该节点新建内嵌职责或组织职责；内置或他人只读模板点击／拖入提示先 Save As；非图视图下按钮置灰并提示切回图视图。内置 `agent_loop`（循环评审）从左栏“组织”目录移出，已施加的既有 Function Block 继续正常运行。
2. **流控判断节点契约**：流控栏拖入的元素不新增运行时组件类型，底层仍为标准 `roles`（Resident）或 `components(kind="effect")`（Effect），附加轻量外观标记 `control_kind`（`filter`、`selector`、`reducer`、`loop`）与对应的端口／连线预设（Filter 多入单出 `output:pass`、Selector 命名多分支、Reducer 多入 `all_arrived` 单出、Loop `output:continue` 带 `max_traversals` 与 `output:done` 回退）。画布以紧凑小判断节点渲染；双击弹出设置面板，可切换 Resident（语义）与 Effect（程序），自动提供默认过滤／选路／汇聚／循环提示词或脚本并展示真实节点 ID（模板内为 key，施加后为 `resident_*` 或 `effect_*`），供用户或工坊助手直接修改。
3. **黑板样式与原语视觉层级**：黑板在 HATG 与工坊共用样式中改为紧凑深色木框小黑板造型（带底部粉笔槽装饰），明显小于 Resident 卡片，并整体理顺 Resident、Event、Effect、Seed、黑板与流控判断节点的视觉区分度。
4. **工坊左下角图例与连线宽命中区**：工坊画布左下角、工坊助手默认位置旁新增与 HATG 画布同款的悬停图例按钮与弹层；共用连线增加透明宽命中轨迹，悬停连线附近即可平稳显示标签与提示。
5. **交办弹卡**：左栏单击或商店预览 `prompt` 交办模板时，不卸载、不替换底层画布与顶部工具栏，改为在画布之上弹出尺寸适中的交办卡片，独立维护未保存确认、编辑、Save／Save As／发布／删除／安装及工坊助手草稿回传。

交办卡片拥有独立的草稿与未保存确认。用户按 Escape 或改选模板时可以取消关闭并继续编辑，画布保留当前相机、选择及撤销历史。在列表和 JSON 视图中，原语、流控两组共九项均显示为禁用。可编辑副本中新增的内嵌职责有独立的职责 key，施加时为其中声明的新建角色分配真实 Resident ID。

## 更新（2026-12-02 补充）：流控节点梯形带引脚契约与 Loop 环形组合

本节补充同日更新节，依据 decision_13725a7900f6 同日补充节，落地任务见 plan_37518a92a511。与上一节中“四个流控均为单节点矩形判断卡”冲突时，以本节为准。

1. **梯形带引脚呈现与可配置输入／输出数**：Filter、Selector、Reducer 在工坊与 HATG 共用 SVG 梯形主体与左右水平伸出的可见引脚线（Filter／Reducer 默认 2 进 1 出左宽右窄，Selector 默认 1 进 2 出左窄右宽）。`control_settings` 新增受控整数字段 `input_count`（1–16）与 `output_count`（1–16，与 `branches` 联动），双击流控设置面板可直接修改输入／输出数量与分支名，被裁引脚存在连线时阻止缩减。
2. **Loop 四要素闭合环形组合**：顶部「流控」栏保留 Loop 快捷入口；点击或拖入时一次性插入由 Target 节点（`from: "target"`）、执行节点（`from: "new"`）、梯形判断节点（1 进 2 出：`continue`／`done`）及下方回环线上常驻可视化计数器（`max_traversals`／`traversal_group`，`done` 为 `limit_fallback_for`）构成的完整闭合环，支持一步 Undo 与多实例 key 自动去重。既有已保存的单节点 `control_kind: "loop"` 继续兼容展示与编辑。

Loop 的工坊插入与 HATG 施加共用同一份结构声明。工坊插入可一步撤销，HATG 施加时把目标空位绑定到所选 Resident，并以本次新建的执行 Resident ID 作为默认次数分组。未连出的 done 是可接线出口；后续从它创建的触发线自动带上同组回退配置。

## 更新（2026-12-03）：紧凑流控梯形与单击流控专属检查器

本节补充 2026-12-02 补充节，依据 decision_13725a7900f6 同日更新节，落地任务见 plan_c8004cbbb591。

1. **流控梯形紧凑化**：Filter、Selector、Reducer 及 Loop 判断节点总宽收窄至约 88–94px（梯形主体约 56–62px，基础高约 34–38px），移除梯形内部图标及「程序／语义」「⋈ 程序」副字，仅居中显示小号单行短名称与左右可见引脚短线。
2. **单击直达流控检查器与去文字化**：单击带 `control_kind` 的节点直接打开流控专属检查器卡片（不再要求双击才能切执行方式或调端口数），顶部以 `Effect | Resident` 分段按钮切换实例化方式，中段用带实时微型梯形示意图的步进器配置输入／输出数量，并预填默认用途说明而非留空。流控与通用原语检查器（Effect、Event、Seed、黑板等）移除大段教学说明文字，仅保留简洁标签、视觉控件、动态状态徽章与错误反馈。

可选的 control_settings.description 保存流控用途，旧节点打开时按流控类型预填。control_settings.confirm_by 记录候选脚本的确认人偏好。编辑已有 Effect 的脚本时，保存设置生成候选脚本，运行版本在确认后替换。模式转换沿用 ConfigureFlowControl 的权限、版本和连线检查。

2026-12-04 补充：Filter、Selector、Reducer 的输入／输出引脚统一采用自动编号 `in_1..in_N`（`invoke:in_N`）与 `out_1..out_M`（`output:out_M`），默认脚本与提示词同步改用 `out_1`、`out_2` 等默认出口名；Loop 判断节点继续固定为 `continue` 与 `done`。流控检查器卡片移除手工填写分支名的输入框，仅保留输入／输出数量步进器与端口编号提示。自定义出口名仍可在 Effect 脚本、Resident 提示词或 JSON 中直接书写，运行时校验与既有旧节点保持完全兼容，已连线引脚在缩减数量时仍受保护。
