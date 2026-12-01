# 迁移旧的 plan 形式 Research Map

研究地图上线前，项目把 Research Map 写成 `knowledge_base/plan/` 中的 plan 条目，正文以 `**Research Map: <Topic>**` 开头，分为 Topic、背景和范围、Directions 三节，每个 Direction 带状态和下属 Research Tasks（`todo_*`）。迁移把它变成地图上的方向，原条目保留为历史。

## 对应关系

| 旧条目 | 地图 |
| --- | --- |
| Topic | 一个顶层方向：`title` 为课题名称，`question` 取 Topic 一节，`approach` 概括“背景和范围”中影响路线的约束 |
| 每个 Direction | Topic 方向的子方向，按原顺序：`title` 去掉 `D1:` 等编号，`question` 取“说明” |
| 状态 `candidate` | `candidate`，`proposal_reason` 写“迁移自 <plan ID>” |
| 状态 `planned`、`doing` | `explore` |
| 状态 `paused` | `watch` |
| 状态 `done` | `explore`，另记一条批注“旧地图标为已完成，请确认是否收束”；结论由人写 |
| Research Tasks | 每个方向一条 `note` 记录，文字为“迁移自 <plan ID> 的 Research Tasks”，`refs` 列出全部 `todo_*`；没有任务时不记 |

Topic 方向本身的姿态取 `focus`，除非项目中已经有别的主攻主题；这时取 `explore`，并在汇报中说明。

## 步骤

1. 用 `GetResearchMap` 确认地图上还没有同名的方向；已有时只补缺少的部分。
2. 用一次 `ApplyResearchMapChanges` 提交：先 `add_direction` 新建 Topic 方向（带 `key`），再新建各子方向（`parent_id` 写 `"$<key>"`），最后逐个 `add_note`。迁移是按人的要求进行的，姿态按上表直接写入。
3. 按 `${code_root}/core_skills/manage-knowledge-base/SKILL.md` 更新原 plan 条目：状态改为 `obsolete`，正文开头说明“已迁移到研究地图：/projects?project=<项目>&view=map”，并更新版本信息。
4. 向发起迁移的人汇报新建的方向和对应关系。
