# 新建与调整定时与自动触发的工作

## 1. 写清这项工作

先判断工作性质：整项都是确定性脚本时，在实际 Lineage 工作位置准备脚本、说明及必要状态，创建 `time.reached → Effect → RunScript`，不创建仅用于启动脚本的 Resident。`RunScript` 使用本站服务运行账号；解释器、依赖、网络与凭据以当前环境为准，不同主机的具备情况各不相同。按需配置 `exclusive_key` 与 `timeout_seconds`，从 `GetScriptRun` / `ReadScriptRunOutput` 读取结果。Resource Backup 的系统 timer 按其专用运维流程保留。

动手前写清以下内容，后面会写进 Resident Workspace 的职责说明 `duties/<工作名>.md`：

- 每次要完成什么，完成的标准是什么。
- 输入从哪里来，产物和业务记录写到哪里。
- 什么时候执行：指定时间、固定间隔、按日/周/月的日历规则，或某个事实发生时（例如文件变化）。
- 需要调用哪些脚本或工具，它们位于哪个目录。
- 失败时怎样处理：直接报告，还是等待后重试有限次数。

## 2. 创建 Lineage 与 Resident

1. 已有合适的 Lineage 与 Resident 时复用。新建 Lineage 时，`CreateLineage` 必填 `title` 和实际 `project_id`；不用虚构项目或提交负责人清单。
2. 需要新的执行者时用 `CreateResident`，按当前 schema 选择 Backend。创建成功后读取实际 Workspace；账号登记不等于已经能执行。
3. 职责说明、工具与状态先写入自有 Workspace。确需额外目录时再用 `BindWorkspace`；Binding 不改变执行身份或权限。
4. 运行身份按主入口的 `run_as_principal` 规则处理。先准备职责和依赖，再施加会启用调度的模板；需要分步编辑既有计划时先暂停事件源，完成后恢复。

## 3. 配置触发

优先使用内置模板“定时工作”：先用 `ListTemplates` 找到 `builtin_key` 为 `scheduled_work` 的模板，再用 `ApplyTemplate` 施加到目标 Resident：`target` 为 `{"kind": "resident", "resident_ids": [<Resident ID>]}`，`parameters` 填写 `task`（每次要做的工作）、`interval_seconds`（周期，默认 3600）和 `jitter_seconds`（随机偏移，默认 0）。施加后 Lineage 中出现一个记录来源模板的 Function Block，包含定时事件源、“运行一次”事件源和两条 Invoke 连线。

手工搭建时先用 `GetLineage` 读取 revision，以它为 expected_version 向 `ApplyLineageChanges` 提交一组 operations。为新组件填写 ref，后续连线用 `$ref:<名称>` 引用同批创建的组件。

1. 添加组件（`op=create, kind=component`），value 中填写 `kind=event_source`，事件类型 `time.reached`。常用配置：
   - `schedule_mode`：指定时间、倒计时或周期；周期可用固定间隔 `interval_seconds`，或日历规则（`calendar_frequency`、`calendar_time`、`calendar_weekdays`、`calendar_day`、`timezone`）。
   - `misfire_policy`：Portal 停机期间错过的触发，`coalesce_latest` 补发一次，`skip` 跳过。
   - `overlap_policy`：上一轮还没结束时，`drop` 丢弃新触发，`queue_one` 排队一次，`latest` 只保留最新一次。
   - `jitter_seconds`：随机偏移，0–86400 秒。多个工作在同一时刻启动或高频执行时应设置；固定间隔触发时小于间隔。
2. 添加组件（`op=create, kind=component`），value 中填写 `kind=event_source`，事件类型 `manual.triggered`，作为“运行一次”入口。
3. 添加连线（`op=create, kind=wire`），把两个事件源分别连到 Resident 的 Invoke 端口，连线配置写同一段任务说明。

由文件变化等事实驱动的工作，用对应的事件源（例如 `file.changed`）代替 `time.reached`。

## 4. 职责说明与连线任务

工作的完整说明写在 Resident Workspace 的 `duties/<工作名>.md`；连线任务只说明这次要做什么并指向它，例如“今天的论文搜集。读 `<职责说明绝对路径>`，按其中步骤亲自完成并汇报”。手动入口需要参数时，写明从触发附带的说明中读取哪些参数。

职责说明应包括：

- 本次目标与完成标准。
- 按顺序要执行的步骤；需要运行的脚本写绝对路径和参数。
- 业务记录与产物的写入位置；需要长期引用的产物登记为资源。
- 失败时的处理方式，以及最后要报告的内容。

确定性步骤做成 Workspace `tools/` 下的小脚本，由 Resident 在工作中调用。触发与执行记录从 Portal 查询；业务确需的记录与产物按职责说明保存，不另造调度状态账本。凭据使用该集成当前支持的配置或授权入口，不假设存在通用密钥文件登记机制，也不把密钥写入任务说明或日志。

## 5. 检查与试运行

1. `GetLineageDiagnostics`：没有错误。
2. 任务授权包含试运行时，对手动事件源调用一次 `TriggerEvent`，用 `ListResidentStates`、`ListTriggerPaths`、`GetTriggerPath` 观察实际执行及产物。只配置未来计划时不额外运行有副作用的任务，明确尚未试运行。
3. `GetComponentRuntime`：核对事件源的 `next_scheduled_at`（计划时间）、`next_due_at`（实际到期时间）及诊断；暂停、一次性已完成等状态可以没有下一次时间。
4. 在 Home 的“定时与自动触发”面板确认这项工作出现在所属 Lineage 的分组下，计划和状态显示正确。

## 6. 日常调整

| 要做的事 | 指令 |
| --- | --- |
| 暂停或恢复调度 | 对定时事件源调用 `SetComponentPaused`（`paused` 为 true 暂停，false 恢复） |
| 修改执行时间或随机偏移 | 对定时事件源提交 `ApplyLineageChanges` 的 update 操作（kind=component，用 changes 提交配置） |
| 修改任务内容 | 对连线提交 `ApplyLineageChanges` 的 update 操作（kind=wire，用 changes.config 提交完整的新连线配置） |
| 立即运行一次 | 对手动事件源调用 `TriggerEvent` |
| 停止当前输入对应的工作 | `CancelInput` |
| 修改模型、推理强度 | `UpdateResidentSettings` |
| 切换 Provider 或账号 | `RestartSession` |
| 永久停止这项工作 | 删除定时事件源（`ApplyLineageChanges` 的 delete 操作，kind=component）；确认不再需要后，经用户同意再删除整个 Lineage |
