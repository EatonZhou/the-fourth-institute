---
kb_id: decision_5d2bf4a72f09
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 18
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T19:21:36Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
metaness: 1
ai_generated: true
links:
  source:
  - resident_e9e3b30b9adf/file/workspace/duties/daily_research.md
  - resident_e9e3b30b9adf/file/workspace/tools/robottool.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/http_overview.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/home.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_home_components.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_workbench.mjs
  related:
  - decision_5ff0cb51ed84
  - decision_00546e28e1e0
  - decision_ef80c6d3b5ee
  supersedes: []
  derived_from: []
---
# Daily News 的每日信息摘要

Daily News 是 Home 的 Get Me Aligned 一级组件中的独立子 Panel，为 Portal 登录用户提供每日资讯报告。同一个 Panel 包含多个**版本**，每个版本是一条独立的日报来源，由各自 Lineage 中的 Resident 检索和撰写：

| 版本 ID | 标题 | 负责的 Lineage | 内容 |
| --- | --- | --- | --- |
| `embodied` | 具身智能 | RobotCompany 调研 Lineage lineage_7e2464bbdb60 | 机器人、具身智能、AI 芯片和相关计算系统的行业报告 |
| `x` | X 资讯 | X bot Lineage lineage_c625a4bee56b | X 平台上 AI 与科技动态的每日资讯日报 |

默认版本是 `x`，版本按钮顺序为 X 资讯、具身智能。页面展示已经生成并校验通过的 Markdown 文档。本 Design 负责用户看到的报告、版本切换、日期语义、读取接口，以及生成任务与 Portal 的责任范围；共享 Workbench 负责 Panel 的布局、折叠、关闭和恢复。

## 用户看到的报告区

Daily News 区域由以下部分组成：

- Workbench 标签行：用 **Daily News** 标识子 Panel，并提供共享的布局和关闭操作；正文内部不重复显示同名标题。
- 版本切换：版本多于一个时，工具栏左上角显示一组版本按钮（复用 Pulse 的标签样式），当前版本高亮。点击另一版本即读取该版本的报告；报告缺失或读取失败时切换按钮仍然保留，用户可以切回其他版本。
- 元信息：显示文档日期和文件更新时间；当今天的文件尚未就绪而页面采用较早报告时，额外显示“最近有效报告”。
- 今日摘要：正文最上方显示简短速览。报告含有“摘要”“今日摘要”“本期摘要”“今日速览”“要点速览”或 Summary 二、三级标题时，页面将该段移到摘要区，保留格式与链接。未提供摘要的报告从编号新闻标题中提取前五条，点击标题滚动到对应详情；没有可提取内容时明确说明未提供摘要。展示层只提取原文，不生成或补充新闻事实。
- 详细信息与讨论：摘要下方默认展示完整报告的其余正文，保留事实、来源、判断、讨论与局限。两部分共用正文滚动区域，长报告不挤出分类工具栏。

**文档日期**是文件名所代表的 Portal 发布日。正文开头另行说明新闻实际覆盖的自然日；日报可能在次日生成，因此两者允许相差一天。读者应以正文的覆盖日期理解新闻范围，以工具栏日期识别 Portal 当前读取的是哪份文件。

该区域没有单独的刷新按钮。页面打开时读取一次默认版本；切换版本、重新加载或再次进入 Home 才会发起新的 Daily News 请求。当前选中的版本只保存在本次页面状态中。

## 设计点

- 拖拽、分组、折叠、关闭或恢复 Daily News Panel 不会重新请求报告，也不会清除已经渲染的正文。
- 切换请求进行中时保留原报告；并发切换只接受最后一次请求的结果，较早响应不能覆盖当前选择。
- 读取成功时，页面显示报告日期、文件更新时间和完整 Markdown 正文。
- 当今天文件不存在时，服务可选择日期不晚于今天的最新有效报告，并把它标为陈旧；页面显示“最近有效报告”。
- 今天文件已经存在但读取失败时，服务返回错误，不用较早报告掩盖故障。
- 没有任何可用文件时，页面显示“今天的新闻报告还没有生成。”。
- 接口、文件或 Markdown 内容异常时，错误只占据 Daily News 区域，Home 的其他内容继续工作。
- 空白文件按空内容处理，不显示一块看似成功但没有正文的报告。
- 各版本相互独立：一个版本缺失或出错，不影响另一个版本的读取。

## 参与组件与工作流

每个版本的生成方都把通过检查的日报写入自己 Lineage Folder 下的 `memory/reports/<YYYY-MM-DD>__daily_news.md`。**Daily News 接口**只选择并读取文件，**Home 前端**负责版本切换、状态文字、摘要提取和正文渲染。

**具身智能版**由「机器人调研 · 研究执行」resident_e9e3b30b9adf 负责。Lineage 中的 `time.reached` 事件源每天触发它，连线任务指向其 Workspace 中的职责说明 `duties/daily_research.md`（decision_5ff0cb51ed84）；确定性的校验、发布和历史记录由同一 Workspace 的 `tools/robottool.py` 完成。一次完整工作按以下方式流动：

1. 定时事件源在计划时间触发，研究 Resident 按职责说明开始当天的调研。
2. Resident 亲自发起至少 16 个检索，其中至少 8 个为中文检索，覆盖指定行业主题并去重来源。
3. Resident 把核实过的新闻写入当天的清单；`robottool.py publish` 检查清单的结构、日期和必要字段，通过后才写出 Markdown 报告。
4. 新闻为 0 条或校验不通过时，Resident 专门再检索一轮；仍不合格则不发布当天报告，并在运行记录中说明。

**X 资讯版**由「X bot · 资讯采集与账号运营」resident_1a7f68704be0 负责。它按 Workspace 中的职责说明 `duties/daily-x-digest.md` 每天采集并核验 X 平台资讯，写出当天日报；日报原文同时写入本 Lineage Folder 的 `memory/reports/<日期>__daily_news.md` 供 Portal 读取，然后再发给订阅者。

用户打开 Home 后，Portal 按服务器本地日期查找所选版本的文件，返回今天的有效报告或符合回退条件的最近报告，浏览器用共享 Markdown 渲染器显示正文。

生成与展示分开，使报告失败不会拖慢 Home 请求，也让 Portal 避免持有生成 Resident 的模型会话。报告文件属于各自的生成 Resident；Portal 只拥有“选择哪份有效文件并怎样反馈”的读取状态。生成失败由各自的每日任务记录并在下一次运行恢复；页面读取失败由用户重载页面或重新切换版本恢复。

新增版本时，在 `http_overview.py` 的版本表中登记版本 ID、标题和负责的 Lineage，并让该 Lineage 按上述文件约定发布日报；前端按接口返回的版本列表生成按钮，无需修改。

## 读取接口

`GET /api/daily-news` 使用 Portal 统一页面身份入口，接受已认证 User 或 Resident，匿名请求返回 401；不接受页面日期选择。可选查询参数 `edition` 指定版本 ID，省略时读取默认版本 `x`；未登记的版本返回 HTTP 400、`status: error` 和可用版本列表。

Web 通过 SocietyService 的 `get_lineage_resource_projection` 读取所选版本负责 Lineage 已登记的 `project_id`，再由不访问数据库的 `lineage_folder_for_project` 定位其 Lineage Folder 下的 `memory/reports`。Lineage 数据库的初始化与结构校验由 SocietyService 负责，Web 读取日报时不打开该数据库。

服务以服务器本地“今天”构造目标文件名 `<日期>__daily_news.md`，在报告目录中查找，并返回以下字段：

| 字段 | 含义 |
| --- | --- |
| `status` | `ok`、`missing` 或 `error` |
| `edition` | 本次读取的版本 ID |
| `editions` | 全部可用版本，每项为 `{id, title}`，按页面显示顺序排列 |
| `requested_date` | 本次请求对应的服务器本地日期；只在 `ok` 时返回 |
| `date` | `ok` 时为实际返回报告的文档日期；`missing` 与 `error` 时为请求日期 |
| `stale` | 是否使用了早于 `requested_date` 的最近有效报告；只在 `ok` 时返回 |
| `path` | 服务实际读取或尝试读取的报告路径 |
| `updated_at` | 文件更新时间；只在 `ok` 时返回 |
| `content` | Markdown 正文；`missing` 与 `error` 时为空 |
| `error` | 读取失败的原因；只在 `error` 时返回，页面直接显示 |

服务先检查今天文件。文件存在且可读时返回 `status: ok` 和 `stale: false`。今天文件缺失时，它按文件名日期排序，从不晚于今天的候选中选最新一份，并返回 `stale: true`。今天文件存在但读取异常（包括文件不可读或 UTF-8 解码失败）时返回 `status: error`；候选也不存在时返回 `status: missing`。SocietyService 暂不可用或登记目录无法解析时，同样返回 Panel 的错误状态，保留原因供页面显示。

`path` 是服务诊断字段，页面不会把主机文件路径当作普通用户可浏览资源。用户对 Daily News 的页面访问权限来自 Portal 登录；各生成 Resident 对网络、模型和报告目录的权限由其运行设置与 Workspace 绑定持有。
