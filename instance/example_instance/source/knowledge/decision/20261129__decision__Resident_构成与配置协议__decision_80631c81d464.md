---
kb_id: decision_80631c81d464
type: decision
project: AI员工
created_at: '2026-11-29'
version:
  number: 8
  created_at: "2026-11-29"
  created_by:
    user: ""
    agent: "resident_9edb49ed68fb"
  updated_at: "2026-12-05T19:22:05Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
ai_generated: true
links:
  source: []
  related:
  - decision_8b2fa224616b
  - decision_c616d197abbb
  - decision_5c62deb8253a
  - decision_0f57656a2acd
  - decision_ccb99a00eebd
  - decision_8838269736d3
  - docs/providers/resident-fork.md
  - decision_68ec875f4384
  - decision_d19b9909a674
  - decision_463fd3e76150
  supersedes: []
  derived_from: []
---
# Resident 构成与配置协议

一个 Resident 由哪些部分构成、每部分怎样配置、新建时各项取什么初值，是创建对话框、`CreateResident`、`ForkResident`、模板、Family、设置页面和 Agent 共同依赖的约定。本篇把这套约定写成协议：每一类配置有唯一的存放位置和读写入口，三条构建路径遵守同一张初值规则，记忆层的边界清楚。

具体的字段细节、取值范围由各自的 Design 维护：运行设置见 decision_8b2fa224616b，上下文来源与组装见 decision_c616d197abbb，Harness 见 decision_5c62deb8253a，稳定身份见 decision_0f57656a2acd，Resident Folder 见 decision_ccb99a00eebd，Workspace 绑定见 decision_8838269736d3，Fork 见 docs/providers/resident-fork.md，Tool 资源见 decision_68ec875f4384，指令见 decision_d19b9909a674。协议没有版本，当前写的就是唯一的形式；旧数据按 decision_463fd3e76150 一次性改写。

## 一、Resident 由什么组成

| 组成部分 | 内容 | 谁负责 |
| --- | --- | --- |
| 身份 | ID、名称、头像、说明、所属 Lineage 与 Family 角色 | Resident 身份与成员归属（decision_0f57656a2acd） |
| 后端 | Provider、账号路由（固定账号或自动选择）、额度切换策略 | 运行设置 owner |
| 模型与运行参数 | 模型、推理强度、服务等级、协作模式、是否允许子 Agent、后端专用参数 | 运行设置 owner |
| Provider 运行权限 | 一个权限预设（`permission_preset`） | 运行设置 owner |
| Prompt | 业务指令（`prompt_context`）、注入策略（`prompt_injection`：哪几类、什么时候送） | 运行设置 owner |
| 能力 | 选中的工具（`tool` 资源 ID）和 Skill | 运行设置 owner |
| Harness | Harness 模式与插件开关 | 运行设置 owner |
| 汇报 | 汇报策略（主动性、质量） | 汇报策略 owner |
| 工作目录 | 自有 Workspace、额外绑定的 Workspace、默认 cwd | Workspace 绑定 |
| 身份文件 | `resident.md`（长期身份说明）及 Resident Folder | Resident Folder |
| 记忆 | 工作摘要、对话与会话历史、职责提示 | 见第五节 |

“运行设置 owner”是保存和读取 Resident 运行设置的唯一组件：设置落在一份配置里，通过 `GetResidentSettings` 读取、`UpdateResidentSettings` 修改，用整份设置的 `settings_revision` 做并发保护。其他组成部分各有自己的负责人和入口，不进入这份配置。

## 二、配置的规矩

- **每一类配置只有一个存放位置和一个负责人。** 能由别的字段算出来的值不存。例如权限只存一个 `permission_preset`；沙箱、审批策略这些由它推出的参数在装配这一轮时按 Provider 计算，不另存一份。
- **读写入口固定。** 运行设置只通过 `GetResidentSettings`/`UpdateResidentSettings` 读写，汇报策略通过 `UpdateResidentReporting`，身份通过 `UpdateResident`，工作目录通过 Workspace 绑定指令。页面、Agent 和脚本使用同一组入口。
- **配置落在它实际生效的 Resident 上。** Family 门面不运行，它的运行设置是 Router Resident 的；读取结果同时给出这份设置所属的 Resident（`runtime_settings_resident_id`），写入时直接指向它。
- **权限只有两个层次。** 一是 Provider 运行权限：这个 Resident 的后端 CLI 能不能读写文件、要不要逐次审批，由一个预设决定。二是 Portal 的权限系统（decision_600ae27b0538）：Resident 能调用哪些指令、读写哪些资源，由权限方案决定，不在 Resident 的设置里逐项配置。Resident 层面可以由人增加或取消的，只有临时凭证。除此之外，Resident 的配置里没有其他权限项；Portal 也不按发送者或调用者对 Resident 的运行设置做临时降级（例如降为只读）。
- **新增一类配置的做法。** 先确定它属于上表的哪个组成部分、负责人是谁、读写入口是什么；有初值的，补进第三节的初值表。不新增存放位置，不为它增加新的权限限制。

## 三、新建时的初值

三条构建路径共用同一张规则：每一项配置取值的优先顺序是**调用给出的值 > 来源的值或模板的值 > Provider 的默认值**，没有任何一项依赖“调用者上一次创建时的偏好”。创建对话框可以用上一次的选择预填表单，那是页面的体验，指令本身只看调用给出的值。

| 配置 | `CreateResident` | `ForkResident` | 模板创建（`new` 角色 / `fork` 角色） |
| --- | --- | --- | --- |
| Provider 与账号 | 调用给出的；否则 Portal 默认后端 | 调用给出的；否则同来源 | 模板角色或使用者选择里给出的；否则 Portal 默认后端；`fork` 角色同 Fork |
| 模型、推理强度、服务等级、协作模式 | 调用的 `settings`，其余用 Provider 默认值 | 复制来源；跨 Provider 时不复制，用目标 Provider 默认值 | `new` 角色用角色设置；`fork` 角色复制来源，再叠加角色设置 |
| Provider 运行权限 | 调用的 `settings`，否则 Provider 默认预设 | 复制来源；跨 Provider 时映射到目标 Provider 的等价预设，映射不出就用目标默认 | 同上 |
| 子 Agent、后端专用参数 | 调用给出的，否则默认 | 复制来源；跨 Provider 时子 Agent 目标不支持就关闭，后端专用参数不复制 | 同上 |
| Prompt：业务指令与注入策略 | 调用给出的，否则默认预设 | 复制来源；跨 Provider 时业务指令只保留系统指令文字 | 同上 |
| 能力（工具、Skill） | 调用给出的，否则空（`hatg_instruction` 始终提供） | 复制来源 | `new` 角色用角色设置；`fork` 角色复制来源再叠加 |
| Harness | 调用给出的，否则默认 | 复制来源 | 同上 |
| 额度切换策略 | 初始策略（不自动切换） | 重置为初始策略，不复制 | 初始策略 |
| 汇报策略 | 调用给出的，否则默认（个人 AMA 门面有自己的默认） | 调用给出的，否则复制来源的汇报策略 | 使用者完整策略 > 角色完整策略；省略时 new 用默认，fork 继承来源；同层顶层 reporting 与 settings.reporting 冲突则拒绝 |
| 工作目录 | 调用给出的路径加自有 Workspace | 复制来源的 Workspace 绑定（不含与目标 Project 同属者），自有 Workspace 新建 | 随创建，模板角色不含绑定 |
| `resident.md` | 空文件 | 从上下文来源复制一次 | new 空文件；fork 从上下文来源复制一次 |
| 记忆：工作摘要 | 空 | 空：新 Resident 的摘要从它自己的工作开始 | 空 |
| 记忆：模型会话与对话 | 空 | 冻结引用来源的有效窗口（`full`、`compacted`、`recent` 或 `message`；`recent_rounds` 为独立整数） | `fork` 角色同 Fork，`new` 空 |

模板创建和 Fork 把角色设置作为调用的一部分一次给出，同一次创建里落下，不再“先创建、后补设置”；`ForkResident` 因此接受 `settings` 参数，与 `CreateResident` 一致。汇报策略保持独立的存放和入口（`UpdateResidentReporting`），`CreateResident` 与 `ForkResident` 也接受 `reporting` 参数，创建时一并写入；创建之后再修改，用 `UpdateResidentReporting`。

## 四、构建流程

三条路径共用这几步，只是第 3 步取初值的来源不同：

1. 校验调用者对目标 Lineage 的写权限，确定 Provider 与账号。
2. 创建 Resident 身份和自有 Workspace，建立 Resident Folder。
3. 按第三节的规则计算每一项配置，一次写入运行设置、汇报策略和 Workspace 绑定。
4. 加入 Family（如调用要求），写入 `resident.md`（Fork 为复制）。
5. Fork 与模板的 `fork` 角色，再冻结引用来源的上下文窗口。

任一步失败，这次创建整体回滚，不留下只创建了一半的 Resident；创建成功后的辅助记录失败（例如记住创建偏好）不触发重复创建。

## 五、记忆层

| 层 | 内容 | 谁写 | 进入上下文 | Fork 时 |
| --- | --- | --- | --- | --- |
| 工作摘要（近期、阶段、长期三层，九字段） | 这个 Resident 当前在做什么、擅长什么、最近结果 | 近期层本人写，阶段与长期层由 Steward 归纳 | 不注入，只供搜索、路由和查看；漏写时提醒 | 不复制 |
| 对话与模型会话 | 说过的话、模型窗口、compact 记录 | 执行服务采集 | 有效窗口（最后一次 compact 起）随会话继续 | 冻结引用来源的有效窗口 |
| `resident.md` | 长期身份说明 | 有管理权限的人 | 按注入策略的 `resident_md` 类送达 | 复制一次 |
| 职责提示 | Lineage 中这个 Resident 所持职责带的提示词（职责记录里的 `memory.prompt`），按四级送达：触发时、每轮、会话开始和压缩后、按需读取；职责清单和“按需读取”那一级写成它自有 Workspace 里的 `duty-manuals.md`，由职责记录生成，不是 Resident 自己维护的文件 | Lineage 的职责记录（`ApplyLineageChanges` 的 `duty_changes`） | 按各自级别送达 | 随职责记录，不随 Resident 复制 |

Skill 和知识库是项目内所有 Resident 共享的资源，不属于某个 Resident 的记忆，不在本协议范围内；一个 Resident 选用哪些 Skill 是它的能力配置（第一节“能力”）。黑板和共享状态是 Lineage 层面的对象，由连线接入 Resident（例如黑板通过 `attach` 连线，共享状态通过事件源和 Effect），不是 Resident 的配置或记忆，不在本协议范围内；见 decision_ed2c1ed5c245 和 decision_71ba0494b93e。

工作摘要只有一份权威数据（时间分层），对外的当前视图由它投影得到，不另存第二份；覆盖轮次只有一处计数。

摘要漏写提醒以 Resident 与最早未覆盖的已完成输入确定稳定消息 ID。返回可投递提醒前，摘要 owner 经对话 owner 读取该 ID 在 Mailbox、对话轨迹及已消费群组中的受理事实；已存在同一摘要提醒时不再生成正文，无论是否仍挂起，均不因模板修订或再次检查创建替代 ID。抑制重复提醒不改变缺口、摘要或覆盖记录。同 ID 的其他业务、缺失受理正文或读取失败必须显式报错，不视为从未投递；消息不可变身份校验保持。

## 六、与现有设计的关系

本协议规定“组成、配置规矩、初值、构建流程、记忆边界”这五件事，各领域 Design 继续维护自己的字段细节；两者不一致时以本协议为准，并同步修改对应 Design。运行设置的字段定义见 decision_8b2fa224616b，注入类别与时机见 decision_c616d197abbb，Fork 的上下文继承见 docs/providers/resident-fork.md，模板中的角色见 decision_b04cac4188bb。
