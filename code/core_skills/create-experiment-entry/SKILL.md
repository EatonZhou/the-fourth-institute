---
name: create-experiment-entry
description: "创建或整理知识库 experiment 条目。用于在 project knowledge_base/experiment 下创建、重命名或修复实验条目，分配 experiment_{code} ID，建立树状探索结构、节点报告、artifacts、jobs/events 元数据，以及为优化实验规划 Git branch/worktree。"
metadata:
  id: skill_ac5499be003f
---

# 创建实验条目

先用 `GetProject` 核对真实项目路径，读取 `GetResourceType(experiment)` 与 `RegisterResource` schema。创建通过 `RegisterResource` 提交当前提供者支持的 `project_id`、`title`、`summary` 等字段，由服务分配 experiment ID 与初始目录；不手造 ID 或注册键，不把创建本身当作启动实验。现有实验先解析资源再修改。

下述探索树是确实需要树状实验时的工作组织方式，不要求每个普通实验都建 Git 分支、作业和候选目录。已有树的格式与操作能力以本站实验提供者和实际元数据为准，不直接覆盖运行中的状态。

## 核心规则

实验条目放在：

```text
projects:<project>/knowledge_base/experiment/
```

文件夹名包含实验 ID：

```text
<short_slug>__experiment_<code>
```

`experiment_<code>` 是稳定 ID。`<code>` 使用 12 位小写十六进制码，例如 `experiment_995d16d8f2d2`。整理旧条目时，先检查引用，再把缺少 ID 的文件夹改名。

## 目录结构

使用最小结构：

```text
<entry_folder>/
  experiment.md
  explore/
    tree.json
    events.jsonl
    jobs/
    candidates/
    nodes/
      root/
        node.json
        report.md
        artifacts/
        worktree.txt
```

`experiment.md` 写目标、baseline、指标、环境、运行方式和恢复方式。

`tree.json` 是探索树的主状态。`events.jsonl` 追加记录动作。`jobs/` 保存任务状态。`nodes/<node_id>/` 保存单个节点的实现记录、报告、产物和代码位置。

## 探索树

每个节点表示一个可独立叠加的优化点。参数 sweep、阈值 sweep 和 profiling 记录放入当前节点的报告或 expansion 工作区。Profiling 附属于节点，节点由优化点承载。

从 `root` 到某个节点的路径定义该节点实验时使用的实现组合。运行子节点时，从父节点实现出发，只加入子节点代表的优化点。

同一个优化点需要接到另一条父路径时，在新父节点下创建新节点，并用 `optimization_point_id` 关联原优化点。执行层保持树结构，概念层用 ID 记录复用关系。

节点状态：

```text
candidate, queued, running, succeeded, failed, rejected, stopped, expanding
```

`stopped` 表示用户或调度器停止该分支。已完成节点保留。恢复分支时，把选中的节点改回 `queued`，或从停止节点继续创建子候选。

## 节点内容

每个节点文件夹包含：

```text
node.json
report.md
artifacts/
worktree.txt
```

`node.json` 至少记录：

```json
{
  "node_id": "X",
  "parent_id": "V",
  "optimization_point_id": "opt_graph_pool_scheduler",
  "title": "Graph Pool Multi-Shape Scheduler",
  "status": "succeeded",
  "metrics": {},
  "reports": ["explore/nodes/X/report.md"],
  "artifacts": [],
  "git": {
    "repo": "/path/to/repo",
    "base_ref": "",
    "branch": "",
    "worktree": "",
    "commit": ""
  }
}
```

`report.md` 写 baseline、命令、环境、结果、判定和 artifacts。延时、准确率、资源占用、正确性检查分开写。准确率未评估时直接说明。

`artifacts/` 保存脚本、日志、JSON/CSV 指标、profiler 输出、截图和资源检查。

## Git 规划

实验需要并行代码分支且工程已有 Git 时，可使用 Git worktree；先读取该工程规则。干净发行代码可能没有 Git，是否有提交历史以实际检查为准，初始化 Git 仅在任务要求时进行。实验工作根目录使用该工程已登记的实验 Workspace，以下 `<experiment_work_root>` 代表这个目录。若任务没有指定、工程也未登记实验工作区，先由任务负责人确定位置并按 Portal 规则登记；实例清单不提供默认实验根目录，不凭旧配置创建目录。例如：

```text
branches:
  experiment/<experiment_id>/root
  experiment/<experiment_id>/<node_id>

worktrees:
  <experiment_work_root>/<experiment_id>/worktrees/<node_id>
```

子节点 worktree 从父节点 commit 创建。最终实验前提交节点实现。把 branch、worktree 路径、父 commit、结果 commit 和 dirty state 写入 `node.json`。

已有 Git 但无法使用 worktree 时，可按工程规则使用独立 checkout；无 Git 时使用隔离的目录副本并记录基线文件摘要，不编造 commit。两个运行中的节点不共用可写代码目录。

## 扩展工作区

扩展节点时，在父节点下创建：

```text
explore/nodes/<node_id>/expansion/
```

这里保存 profiling 笔记、调研笔记、候选列表和生成子节点的过程记录。扩展节点的 agent 可以在这个工作区运行 profiling，用 profiling 结果提出新的优化点。父节点的 `report.md` 只保存父节点实验结果。

候选按预期收益、验证价值和用户给定的资源预算排序；保留尚待验证的假设，不把探索 Skill 变成无限制的资源消耗授权。

## 性能分析

性能分析用于提出子节点、选择实现方式和解释实验结果。扩展节点的 Agent 需要理解瓶颈时，应主动运行性能分析，再根据结果生成候选优化点。节点标题和优化点描述新方案，例如内核数据流、内存布局、调度方式、缓存结构或运行时接口。

GPU 相关节点应按需要自主选择 profiling 工具。常用工具包括：

- `nsys` / Nsight Systems：分析 CPU/GPU 时间线、kernel launch、同步点和数据拷贝。
- `ncu` / Nsight Compute：分析单个 kernel 的 occupancy、register、stall、memory throughput、cache hit 和 tensor core 使用。
- PyTorch Profiler：分析 PyTorch op、CUDA op、调用栈和 memory。
- Triton benchmark/profiler：分析 Triton kernel 的候选实现。

这些工具只是常见选择。Agent 可以根据实验选择其它工具；系统缺少工具时，Agent 应自行安装或配置。安装失败时，在 expansion 记录原因，并用可获得的替代工具继续推进。

Profiling 产物放入：

```text
explore/nodes/<node_id>/expansion/profiling/
```

如果 profiling 用于实现当前节点，也可以把关键 trace、summary 或命令复制到该节点 `artifacts/`，并在 `report.md` 写清楚 profiling 怎样改变实现判断。

## 事件

树状态变化写入 `events.jsonl`：

```text
candidate_created
candidate_confirmed
node_queued
node_run_started
node_run_completed
node_run_failed
node_stopped
branch_stopped
optimization_point_copied
report_written
expansion_note_written
chat_command_received
```

每条事件记录 timestamp、actor、node_id 和 payload。

## 完成检查

- 文件夹名包含 `experiment_<code>`。
- `experiment.md`、`tree.json`、`events.jsonl`、`jobs/`、`nodes/` 存在。
- `root` 节点指向 baseline。
- 终态节点包含 `node.json`、`report.md`、artifacts、status、metrics 和 Git 位置。
- 复用的优化点用 `optimization_point_id` 关联。
- 停止分支和未完成任务有明确状态。
