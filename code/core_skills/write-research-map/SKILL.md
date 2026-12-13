---
name: write-research-map
description: 维护 Project 的研究地图（项目页“研究地图”，功能工具 GetResearchMap、ListResearchMapChanges、ApplyResearchMapChanges）。整理或起草研究方向、提出候选方向、记录方向的进展与产出、接手人交来的研究方向、处理“研究地图每日整理”，或把旧的 plan 形式 Research Map 迁到地图时使用。
metadata:
  id: skill_5c7f37840b1b
---

# 维护研究地图

研究地图是一个 Project 的研发方向图，设计见 decision_9d15ae2053c4。每个项目一张：顶层方向是大的研究主题，子方向是主题下的路线。方向不再往下拆任务，负责它的团队（Lineage）就是执行单位；具体工作留在团队和知识条目里。人在项目页 `/projects?project=<项目>&view=map` 上看地图、做决定。

## 谁做什么

- 人：决定方向的姿态（主攻、探索、观望），接纳或丢弃候选，收束并写结论，把方向交给团队。
- Project Resident：根据项目知识起草候选方向，回答人在项目对话里的请求，收到“研究地图每日整理”时按 `./daily-tidy.md` 整理。
- 负责方向的团队 Leader：收到“请你的团队负责这个研究方向”时按 `./team-work.md` 工作。

## 工作规则

- 先在 Resident 工具页选择 `builtin:research_map`。`GetResearchMap` 返回地图与时间线。方向的 `output_counts` 为可读产出总数，`outputs` 最多列最近 30 项。用 `ApplyResearchMapChanges` 一次提交一组改动，`expected_revision` 取刚读到的 `revision`，冲突时重读再提交。`ListResearchMapChanges` 默认读修订历史。查时间窗内全部当前产出时用 `view=outputs`，传入 `since` 与 `until`，即使本页无结果也要继续读取，直到没有下一页游标。
- 姿态和结论属于人。Resident 新增方向时不写 `stance`，方向即为候选，并在 `proposal_reason` 写明依据和引用的资源 ID；不把方向改成主攻、探索、观望、已收束或放弃，也不写 `conclusion`，除非人在当前对话里明确要求。需要人决定时，在方向上记一条批注并在回复里列出。
- 进展用 `add_note`（`kind` 为 `progress`）记在方向上：一条写一件事，引用的资源放进 `refs`。地图只记录进展。
- 产出不在地图上登记：知识条目在 YAML 头部 `links.related` 写上方向 ID，地图自动列出它。
- 不删除别人提出的方向；认为重复或过时时写批注说明，由人处理。
- 旧的 `todo_*` 研究任务只作为时间线记录的 `refs` 引用，不再为方向创建新的研究任务 TODO。

## 按需阅读

- `./daily-tidy.md`：Project Resident 收到“研究地图每日整理”时。
- `./team-work.md`：团队 Leader 接手一个方向时。
- `./migrate-plan-map.md`：把 `knowledge_base/plan/` 中以 `**Research Map:` 开头的旧条目迁到地图时。
