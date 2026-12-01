---
name: scheduled-work
description: 创建、改造、调整或审计 TFI Portal 中定时或由事实自动触发的工作。需要判断与写作的工作由普通 Resident 亲自承担：职责说明写在 Resident Workspace，time.reached 等事件源经连线触发，连线任务指向职责说明；整项无需模型判断的维护由 time.reached → Effect → RunScript 执行，只有 Resource Backup 保留 systemd timer。用于新建定时或事件驱动的任务、修改定时计划与随机偏移、暂停或恢复调度、把旧的 agent.yaml 与 systemd Agent 程序迁移过来，以及检查这些工作是否健康。
metadata:
  id: skill_81cff74d2df7
---

`${code_root}` 是当前实例后台服务的代码目录；实例文件写成区域写法（例如 `skills:<名称>/`），用 `${code_root}/scripts/resolve_instance_path.py` 解析。工作位置使用当前 Resident 的 Workspace 或正式 Lineage 目录。先解析实际值再执行，不根据其他实例路径推断。

# 定时与自动触发的工作

## 核心模型

- 先分清工作性质：需要判断、检索、写作的工作由普通 Resident 亲自完成；整项无需模型判断的维护（定时检查、同步、索引、转发、清理）放在 `<Lineage Folder>/scripts/<name>/`，由 `time.reached → Effect → RunScript` 执行，状态放同目录 `state/`；Resource Backup 保留系统层 timer，使备份独立于被备份系统。
- Resident 承担的工作写成职责说明 `<Workspace>/duties/<工作名>.md`；确定性的小步骤做成 Workspace `tools/` 下的脚本，由 Resident 在工作中调用。连线任务指向职责说明，不是“去运行某个旧脚本”。Resident 没有类型字段；不写 `agent.yaml` 清单，不登记专用命令。
- 承担这类工作的是普通 Resident，没有单独的种类：它可以是团队 Lineage 的一名成员，也可以独自占一个 Lineage。与其他工作没有协作关系的独立工作适合单独建一个 Lineage。
- 计时统一由 Lineage 事件完成：`time.reached` 事件源连到 Resident 的 Invoke 端口，连线写明每次要做的工作；同时连一个 `manual.triggered` 事件源，作为“运行一次”的入口。内置 Function Block“定时工作”提供这套组合。
- Lineage 可选配置 `run_as_principal: {kind: user, id: <User ID>}`；没有配置 User 时，自动事件仍可触发，Resident 使用自身身份与权限执行。Leader 是协作关系，不是定时任务必填的执行身份。只按用户授权与当前 schema 配置运行身份，User 字段填 User ID。
- Home 的“定时与自动触发”面板（Scheduled & Triggered）按 Lineage 分组显示这些 Resident。暂停与恢复调度、修改定时、运行一次、取消当前运行和修改模型，都对应 HATG ISA 指令。
- 具体能力以当前指令 schema、`ListComponentTypes` 与 `GetTemplate` 为准；本站规范通过工程的当前设计索引查询，不依赖源站固定 Design ID。

## 启动流程

1. 遵循当前上下文中的 Agent 共用规则；尚未物化时再读取 `${code_root}/core_skills/tfi-agent-rule/SKILL.md`。
2. 在 Home 的“定时与自动触发”面板或资源搜索中查找功能相同的 Resident。已有时，优先调整它的触发计划或任务说明。
3. 按任务读取：
   - 新建这类工作，或调整已有的：`./create.md`
   - 把旧的 `agent.yaml` 与 systemd Agent 程序迁移过来（分类、写职责说明、提炼工具、删除旧目录）：`./migrate.md`
4. Portal 对象的读取和修改通过 HATG 指令集完成：有 `hatg_instruction` 时直接调用，没有时用 `${code_root}/scripts/resident_hatg_instruction.py`，在子命令前传入 `--resident-id <当前执行者 Resident ID>`。先用 `GetInstructionSchema` 核对参数。职责文档与脚本使用文件编辑工具写入实际 Workspace；不直接编辑数据库或 Lineage 内部状态。
5. 当前指令集缺少 Resident 工作所需的能力（例如随机偏移、暂停事件源）时，停止并向用户报告缺少哪条指令或哪个配置项，不用 systemd、脚本轮询或直接改写文件替代。

## 禁令

- 不创建 Lineage 目录或 lineages 区域下的 `<Name>/agent.yaml`、Agent Tools registry 或任何其他注册清单；不为 Resident 的工作创建 systemd unit（系统层定时维护只保留 Resource Backup）。
- 不让连线任务只是“进入某目录执行 main.py run-once”，不在 Portal 中加“不调用模型、直接运行命令”的执行方式。
- 不给 Resident 或 Lineage 添加类型字段，不按目录名或标题推断身份。
- 不把互不相关的定时工作塞进同一个 Lineage。
- 不直接修改 Lineage 文件、LineageData 或运行时状态。
- 不以“事件源处于启用状态”判断工作健康；以 Resident 状态、Lineage 运行记录和诊断为准。
- 不把密钥写进任务说明、连线配置或 Skill。
