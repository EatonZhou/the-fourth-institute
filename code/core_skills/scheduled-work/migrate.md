# 把旧 Agent 程序迁移过来

旧 Agent 程序是旧布局共享目录 `Agents/<Name>/` 下的一套代码：`agent.yaml`、`src/main.py`、systemd timer、Watchboard 清单，常常还由脚本拼提示词再投递给某个 Resident。迁移的目的不是让 Resident 定时去跑这些旧脚本，而是把工作放到它该在的层：

- **需要判断、检索、写作的工作** → Resident 亲自做。职责说明写在 Resident Workspace，连线任务指向它。
- **纯机械的维护**（定时检查、同步、索引、转发、清理）→ `time.reached → Effect → RunScript`，不占模型；Resource Backup 保留系统层 timer。

按本次迁移授权处置旧目录与服务。先保留有效业务产物并核对所有调用方，旧目录的删除以授权和核对结果为准。

## 1. 盘点

在自有 Workspace 的迁移记录中逐项列出：

- `agent.yaml`：`id`（`resident_*`）、命令及参数、超时与重试。
- `systemd/`：timer 计划、`RandomizedDelaySec`、`Persistent`，已安装的 user unit。
- 代码中每个步骤：哪些是判断与写作（拼给模型的提示词、评审标准），哪些是确定性动作（查重、校验、格式化、发布、记录状态）。
- 输入、产物和状态文件的位置；用 `rg` 查明 Portal 或其他程序读取的实际路径。
- Lineage 中现有的事件源、连线和 Watchboard。

## 2. 分类

| 工作性质 | 去向 |
| --- | --- |
| 全部是确定性脚本，不需要判断 | Lineage：`scripts/<name>/` 放脚本与 `README.md`、`state/` 放状态；时间事件连接调用 RunScript 的 Effect。Resource Backup 的 timer 保留。 |
| 核心是判断、检索、写作 | Resident 职责（第 3–5 步）。 |
| 两者混合 | 拆开：大批量、无需判断的检查用 RunScript；需要判断的审阅、归并、写作成为 Resident 职责，必要时读脚本产出。 |
| 外部事件到达后要人工或 AI 处理（例如审批、链接） | RunScript 桥接把事件写进 Resident Workspace 的固定文件，再用 `file.changed` 事件源触发 Resident；或者直接用带说明的 `manual.triggered` 事件源。 |

## 3. 写职责说明

在 Resident Workspace 写 `duties/<工作名>.md`，把旧代码里的提示词、标准和校验规则改写成 Resident 自己的工作说明：

- 目标与完成标准；输入从哪里读；按顺序的步骤。
- 质量标准与范围（只允许修改哪些位置）。
- 产物写到哪里、格式是什么；需要被 Portal 读取的产物放在约定位置。
- 失败时怎么办（修一次再试、如实记录，不无限重试）。
- 收尾：在回复中汇报结果；执行状态由 Portal 记录，业务证据按任务需要保存。

多个触发共用的标准（例如档案格式）单独成文，各职责说明引用它。`resident.md` 简要写明 Resident 负责什么、职责说明和工具在哪里。

## 4. 提炼工具

把旧代码中确定性的部分提炼成 Resident Workspace `tools/` 下的小脚本：查重、挑选待处理对象、格式与质量校验、正式资源写入、发布、记录业务状态。

- 工具自包含，不 import 旧 Agent 目录，不调模型，不替 Resident 做判断。
- 写知识条目时按 `manage-knowledge-base` 使用正式资源写入指令，由服务维护版本与操作者审计；工具不导入私有知识后端盖版本或手填执行者。
- 调用 Portal 能力只用当前 Resident 身份的 HATG 指令（`resident_hatg_instruction.py`），不调用私有后端函数。没有公开接口的功能停下来向用户报告，不绕过。
- 需要保留的状态文件搬到 Workspace `state/`。
- 用隔离样本或只读预演验证等价行为；真实写入和发布仅在任务授权范围内执行，使历史数据只处理一次。

## 5. 改 Lineage

- 定时连线的任务说明写成：“读 `<职责说明绝对路径>`，按其中步骤亲自完成……，并汇报。”日常任务的 `unavailable_policy` 用 `queue`。
- 只保留人真正会用的手动入口：“立即运行”，以及需要参数的请求（例如“研究链接”，参数从触发附带的说明读取）。旧的 inventory、status、doctor、dry-run 之类调试入口删除（`ApplyLineageChanges` 的 delete 操作，kind=component）。
- 连线可以直接指向真正做事的 Resident（`ApplyLineageChanges` 的 update 操作，kind=wire，changes.target 指定目标），不再由一个 Resident 跑脚本去投递给另一个 Resident。
- 改动期间暂停定时事件源；改完用 `SetComponentPaused`（`paused: false`）恢复，用 `GetComponentRuntime` 确认 `next_due_at`，`GetLineageDiagnostics` 无错误。
- Workspace：`UnbindWorkspace` 解除旧 Agent 目录；`BindWorkspace` 绑定 Resident 实际要写的目录。
- 展示入口按实际依赖盘点。用当前公开指令修改关联；需要工程变更时进入正式开发流程，不直接编辑数据库。展示产物使用正式 Workspace 文件或项目资源地址，不沿用旧 Agent 目录或猜测 Lineage 路径。

## 6. 清理

- 业务产物和需要保留的历史搬到新位置后，删除旧 `Agents/<Name>/` 整个目录和已安装的旧 user unit。
- Portal 中指向旧目录的路径、常量和测试一并删除或改写。
- Skill、知识库规格和说明文档中描述旧 Agent 的部分改为新的结构。
- 迁移记录写明：新职责说明与工具、事件源与连线、RunScript 脚本、保留的 Resource Backup、删除的内容、无法迁移的功能及原因，并向用户汇报。

## 做法要点

- 连线任务写成“进入旧目录执行 `main.py run-once`”之类，让 Resident 只当脚本启动器。
- 在 Portal 中增加“不调用模型、直接运行命令”的执行方式。
- 把机械维护塞进 Resident，或把需要判断的工作写成不调模型的脚本。
- 假定实例一定有 Git 或可恢复备份。迁移前查明恢复来源；清理只覆盖已迁走内容和明确授权的旧程序。
