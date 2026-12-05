# 4C. 日常协作实践（下）：自我迭代、个性化投影与多 Agent 深度协作

这一篇分享 TFI Portal 最与众不同的点：
1. **边使用边开发**：发现 Portal 有 Bug 或缺个顺手的小功能？**不用等上游发版，直接找软件里自带的 `Portal 开发` 团队改！**
2. **界面随任务生长（个性化投影）**：觉得聊天框加文件树不够直观？让 **`投影工坊`** 给你长出一个专属交互工作台，甚至改完界面反过来整理 Agent 团队！
3. **多 Agent 深度协作与科研资产复利**：怎样把几十个 Agent 组织成真正能攻克复杂工程和科研课题的团队，并把每一轮讨论变成可复用的长期资产。

---

## 一、Portal 自我演化：收 Bug、改功能与自动验收闭环

你在部署完开源版 TFI Portal 后，会发现项目里已经自带了一个蛮大的 Lineage——**`Portal 开发`**（也在顶栏开发入口 `/development` 直接可见）。

它本身就是一个**多层嵌套的 Family**，你平时完全不用记里面几十个成员谁是谁，**只需要对着总门面 `Portal 开发` 说话**，背后的团队就会像一家高效运转的软件公司一样自动分工：

- **开发团队（内部 Family）**：包含架构成员（维护模块地图与规范核对）、演化成员（规划改进方向）和 Portal 开发成员（写代码、修 Bug）；
- **测试团队（内部 Family）**：包含测试调度成员、回归执行成员，以及按功能模块划分的 **TAU（Test by Agent Use）验收成员**；
- **投影前端团队（内部 Family）**：专门负责打造和打磨开发工作台的可视化界面；
- **阶段汇报成员**：定时或在每次发布后，自动替大家整理“最近改了啥、修好了啥”。

### 日常提 Bug 与加功能
1. **随手反馈**：用 Portal 时遇到页面报错、交互别扭，或者突发奇想想加个小按钮？直接打开 **Portal 开发** 的对话门面把现象截图和诉求扔给它（也可以发到首页 **Notice Board** 的 `Bug` / `需求` 分类汇总）。
2. **从想法到规范与计划**：开发团队会先核对当前设计规范（`SPEC.md` 索引的 `decision_*`）和改进计划（`IMPROVE.md` 索引的 `plan_*`），重要变动先出设计或 Plan 给你拍板。
3. **Dev 体验 → 按文件快速发布 Release**：代码改动先在 **Dev 部署**里生效让你亲自体验；确认没问题后，开发团队按改动文件定向发布到正式 **Release**（纯前端静态改动甚至无需重启服务），发布完成后还会自动触发 `portal.release_published` 事件，跑一轮架构核对和进展汇总。

> **小彩蛋**：这套“嵌套 Family + 架构骨架 + WALL + TAU + 投影工作台”的软件工程范式是通用的——你可以用同一套思路，为你们自己团队正在研发的任意软件代码库，建出一支专属的智能开发团队。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的双工作树快速发布、WALL 索引与 TAU 验收参考</summary>

- **Dev / Release 双工作树流程**：
  - 所有参与开发的 Resident 共用 Dev worktree，通过 Portal Router 在同一站点下按用户切换 Dev / Release 视图；
  - 修改 Dev 代码后运行 `./scripts/portal_services request-restart dev`（静态资源改动无需重启）；
  - 定向验收通过后，在仓库根目录执行按文件快速发布（不等待全仓库干净或全量测试）：
    ```bash
    python3 code/scripts/tfi_dev.py publish --message '<说明>' --path code/<文件>...
    ```
    （纯静态资源修改可加 `--no-activate`；通过 ISA 发布时调用运维 Lineage 的 `RunScript` 系统脚本 `publish_release`。）
  - 每次成功发布激活后，系统向 PostgreSQL 写入发布事实并触发 `portal.release_published` 原生事件源。
- **规范与计划联动**：新增或改动功能时同步更新 `SPEC.md` 对应的 `decision_*` 条目；完整实现某份 `plan_*` 并发布后，务必调用 `UpdateResource` 将其 `status` 更新为 `implemented`，避免被其他 Resident 重复认领。
- **TAU 验收**：如需启用浏览器自动化 TAU，需在测试实例按需安装 Playwright + Chromium（位于 `management_portal/features/test_framework/tau_runtime/`）。

</details>

---

## 二、投影工坊与个性化前端投影：让界面跟着业务自己长出来

> 尚在开发中，敬请期待。

---

## 三、多 Agent 深度协作套路：怎样组织一支能打硬仗的 AI 团队？

当你不再满足于单兵作战，而是想让 5 个、10 个甚至几十个 Resident 协同攻克一个大课题时 可能用得到。

### 1. 把好用的协作套路存成“模板”与 Function Block
不要每次都从零画图和敲重复提示词！Society 内置并支持团队自建三类可复用资产：
- **Prompt 模板**：比如“GitHub 方案搜寻”、“录音整理为知识库条目”，拖到节点或输入框里补齐中括号内容即发；
- **结构模板**：比如 **Agent Loop**（干完一轮自动交给评审检查，不过关打回重做，达标或达上限自动结束循环）、**固定提醒**、**定时工作**、**定期检查进展**；
- **Function Block**：把验证好用的多节点子图打包成一个模块，放进别的 Lineage 就能直接复用；日后升级模块定义，所有用到它的团队还能一起受益。

> 好用的团队 Harness 模板尚在开发中……

### 2. 用统一资源 ID 串联全链路科研与研发资产

TFI Portal 里，论文、知识条目、代码仓、实验记录、论文手稿、工作台和汇报都有全局唯一、永不失效的统一资源 ID（如 `paper_...`、`decision_...`、`repo_...`、`article_...`、`report_...`）。一条完整的研究流水线可以丝滑闭环：

1. **读文献（Paper Library）**：论文统一入库，支持语义检索、一键导出 BibTeX，还能派后台任务自动做精读摘要、图表解析、翻译与审稿评论；
2. **攒认知（Project Knowledge Base）**：讨论中冒出好洞见（`insight`）、关键决策（`decision`）或待解疑问（`question`），随时让 Resident 归档入库，下次任何人、任何新 Resident 贴个 ID 就能接着聊；
3. **做实验与写代码（Repo + Experiment + Device）**：代码仓与实验记录统一登记、关联到远端 GPU 服务器跑出可复查的结果；
4. **写论文与出汇报（Article + Home Report）**：在 Article 工作区里和 AI 协同写 LaTeX 手稿；阶段结束时，让 Resident 把关键进展打包成正式的**汇报资源（`report_*`）**——既可以做成图文交互解释页，也可以合成带字幕和动画的讲解视频，把汇报链接丢给团队，大家随时回看同一份固定版本。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的协作原语、黑板与汇报资源 HATG 指令速查</summary>

- **“创建团队：”标准协议**：`GetLineage` → `CreateResident` / `ForkResident` → `ApplyLineageChanges`（携带 `expected_version` 与稳定 `idempotency_key`）→ `GetLineageDiagnostics`（无 error 后继续）→ `TriggerEvent` → `WatchTriggerPath` / `ListResidentStates` 跟踪至产物验收完成。
- **黑板操作指令**：`ListBoardEntries`、`CreateBoardEntry`、`SetBoardReadPosition`、`DeleteBoardEntry`、`WatchBoard`（通过 `GetLineage` 获取当前 Lineage 的黑板 ID 与 `attach` 权限）。
- **模板与模块**：`ListTemplates`、`GetTemplate`、`GetTemplateApplyPreview`、`ApplyTemplate`、`ListTemplateStore`。
- **知识与资源流转**：统一通过 `SearchResources`、`ResolveResource`、`ReadResource`、`RegisterResource`、`UpdateResource` 读写；Paper 专用工具提供 `ExportPaperBibtex`、`GetPaperTranslationBinding`；汇报固定解释包登记为 `report_<12位码>` 统一资源类型，保留版本历史与来源权限校验。

</details>

---

下一篇 👉 **[5. 设计哲学与系统架构：为什么这样设计？](05-philosophy-and-architecture.md)**；或者直接跳到最后一篇看上手阶梯和排障 FAQ 👉 **[6. 团队能力演进阶梯与避坑 FAQ](06-maturity-roadmap-and-faq.md)**！
