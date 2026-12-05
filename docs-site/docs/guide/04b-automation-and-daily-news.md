# 4B. 日常协作实践（中）：每日情报官与后台自动巡逻

如果只把 AI 当成“你敲一下它动一下”的问答工具，你每天的时间还是会被各种重复巡检、查新闻、追论文、盯磁盘占满。  
这一篇分享我们团队如何用 **Daily News、定时与事件驱动自动化、以及 Watchboard 仪表盘**，养出一批**不用催、按时干活、出了问题主动汇报**的后台 Resident。

---

## 一、Daily News：把团队专属的“每日情报官”挂上首页

每天早上打开 Portal 首页的 **Get Me Aligned → Daily News**，你会看到一份结构清晰、带今日速览和可追溯来源链接的行业日报，顶部还支持像切频道一样在多个栏目之间一键切换（例如我们团队日常跑着“行业科技/社交动态”和“具身智能与硬件前沿”两个完全独立的日报栏目）。

### 这背后是怎么运转的？（非常值得照抄！）

TFI Portal 里的 Daily News **并不是硬编码的爬虫**，而是**用普通 Resident + 定时触发 + 确定性校验脚本**组合出来的标准范式：

1. **闹钟叫醒**：在负责调研的 Lineage 里放一个定时事件源（`time.reached`），每天固定时间自动给调研 Resident 发任务。
2. **AI 负责找、读、甄别与撰写**：调研 Resident 按自己 Workspace 里的职责文档（比如要求每天发起多轮中英文检索、去重、核实一手来源、挑出真正值得团队讨论的趋势和局限）完成当天调研。
3. **脚本负责把关和发布**：调研完不是让 AI 随便吐一段文字了事，而是交给一个确定性检查脚本，核对日期、字段结构、链接完整性——**校验通过才写出正式日报 Markdown**；如果当天有效新闻为 0 或格式不合格，就让 Resident 再补一轮检索，绝不用烂报告糊弄团队。
4. **首页自动呈现**：Portal 首页按服务器日期自动读取对应目录的最新日报，如果今天的还没出，会体贴地回退展示“最近有效报告”并标明日期，绝不会一片空白或报错拖垮首页。

### 你们团队怎么 10 分钟加上自己的日报栏目？
想每天自动收“竞品动态日报”、“arXiv 某细分领域日报”或“内部线上告警日报”？  
人类只需要想清楚**你想看什么主题、每天几点看**，然后直接找 **`Portal 开发`**（或新建一个 Lineage 的 Leader），把下面的折叠块贴给它说：“**帮我仿照 Daily News 的范式，建一个每天早上 8 点跑的 `<你的主题>` 日报 Lineage，并挂到首页栏目里。**”

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的 Daily News 栏目接入与文件契约</summary>

- **文件产出约定**：每个栏目的负责 Lineage 将校验通过的日报写入其 Lineage Folder 下的：
  `memory/reports/<YYYY-MM-DD>__daily_news.md`
- **摘要区自动提取**：正文使用 `摘要` / `今日摘要` / `本期摘要` / `今日速览` / `要点速览` / `Summary` 二级或三级标题时，首页会自动将该段置顶渲染到速览区，其余正文保留在下方滚动区。
- **栏目注册位置**：在实例根目录 `site.json` 的 `deployment.daily_news.editions` 中配置各栏目的 `title` 和对应的 `lineage_id`（第一项为默认栏目），前端按 `GET /api/daily-news` 返回的栏目列表自动渲染切换按钮，无需改前端代码。
- **推荐质量保障模式**：将检索要求、去重规则、信源白名单写成 Resident Workspace 中的 `duties/daily_research.md`，并在同 Workspace 配一个只做结构校验与落盘的 Python 脚本，由 Resident 调用校验通过后再发布。

</details>

---

## 二、定时与事件驱动自动化：一条黄金分工法则

在 TFI Portal 里，没有专门的“后台机器人”特权类型——**任何普通 Resident 只要在 HATG 画布上连一个事件源，就能变成 24 小时待命的自动化员工**。所有定时与自动任务都能在首页的 **定时与自动触发** 面板里统一查看、暂停或手动点“运行一次”。

### 一定要记住的黄金分工法则
- **需要理解、判断、总结、写东西的工作** → 连给 **Resident**（由模型思考执行）；
- **纯机械、固定步骤、需要绝对稳定幂等的工作**（比如采集磁盘容量、跑一次固定脚本、定时拉接口状态） → 直接用 `Event Source → Effect（RunScript）`，**连 Token 都不花**，既省钱又零幻觉！

### 最常用的三种自动触发方式
1. **按时间触发（`time.reached`）**：支持每天/每周/每月定时（如每天早上出日报、每周五整理周报）或固定间隔轮询。
   - **贴心的防堆叠机制**：万一服务器停机错过了 5 次闹钟，或者上一轮干活太慢还没结束怎么办？Portal 内置了 `misfire_policy`（错过多次默认只补发最新一次，不会炸队列）和 `overlap_policy`（上轮没完时默认跳过或最多排队一次），完全不用担心定时任务雪崩。
2. **按文件变化触发（`file.changed`）**：盯住 Workspace 里的某个文件或目录，一有新文件落盘立刻触发下游 Resident 开始处理（比如新实验日志一写入，自动跑分析总结）。
3. **按业务事件触发**：比如 `portal.release_published`（每次代码成功发布到 Release 后自动触发架构核对与进展汇报）、`resident.message_received`（监控活跃度变化）等。

### 抄作业灵感：我们团队日常在跑的 4 类后台自动化
1. **论文搜集 Agent**：按时去学术源按团队关注的关键词搜集新论文，自动下载 PDF、提取作者/摘要/核心亮点并登记进 Portal 论文库，早上来直接翻筛选好的精选列表。
2. **知识库巡检与审计团队**：定期扫描项目知识库，揪出内容互相矛盾、已经过时、或者格式/链接失效的条目，整理成待清理清单供人拍板，防止知识库越用越乱。
3. **运行时容量与磁盘告警**：纯 `RunScript` 定期巡检数据库连接、队列积压和磁盘水位，一旦持续超过阈值自动给管理员 Mailbox 发去重告警（还能联动 Telepus 推到微信！）。
4. **研究地图每日变更摘要**：针对正在活跃推进的科研项目，每天自动梳理研究地图（Research Map）里各研发方向的新产出，按方向分组推送精简摘要，没变化就不打扰。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的定时与自动触发 Lineage 搭建规范</summary>

- **内置模板快速套用**：Society 内置了 **定时工作**（每日固定时间推进 + 手动“运行一次”）和 **定期检查进展** 等结构模板，可直接通过 `ApplyTemplate` 施加到目标 Resident，或用 `ApplyLineageChanges` 显式添加 `time.reached` / `file.changed` / `portal.release_published` 事件源。
- **关键策略字段**：
  - `misfire_policy`：`coalesce_latest`（默认，停机期间错过多次仅补发最近一次）或 `skip`；
  - `overlap_policy`：`drop`（默认，上一轮未结束则丢弃本次）、`queue_one`（最多排队一条）或 `latest`（覆盖未执行的旧触发）。
- **纯脚本维护**：无需模型推理的定时检查直接使用 `time.reached → Effect(RunScript)`，利用 Lineage 共享状态（`GetSharedState` / `UpdateSharedState` 带 CAS 期望值）保存水位与告警去重状态，使用固定幂等 ID 调用 `CreateNotification`。
- **身份要求**：自动事件使用所在 Lineage 当前 Leader 的身份执行，配置前确保 Lineage 存在有效 Leader，并用 `GetLineageDiagnostics` 确认无 error 诊断。

</details>

---

## 三、Watchboard：给后台 Resident 装上一块“可视化仪表盘”

当你养了一个天天干活的后台 Resident（比如收发微信的 Telepus、每天爬论文的收集器、管理团队私网设备的运维助手），如果每次查状态、改配置、点一下“立刻运行一次”都要在聊天框里打一大段自然语言，既慢又不直观。

**Watchboard（监控板）** 就是为了解决这个问题：给任意 Resident 装上 Watchboard 后，它的聊天界面旁边就会多出一块**可视化操作面板**，让人类既可以和它聊天，也可以直接点按钮、看实时状态、改配置文件！

### 两个特别酷的实战案例
1. **通用三联面板（给所有脚本型后台 Resident 用）**：左边看实时状态卡片（上次几点跑的、成功了几条、有没有报错），中间在线编辑它的配置文件（如关注的关键词清单、推送频率），上面一键点“立即运行一次”或“检查状态”。
2. **专用定制前端应用（Watchboard Application）**：
   - **Telepus 渠道面板**：把 Telegram 联系人管理和微信 ClawBot 扫码绑定、提醒开关直接做进了 Telepus 门面的 Watchboard 里，全员自助扫码绑定；
   - **团队私网设备管理面板（WireGuard Private Access 模式）**：团队如果要用 VPS + WireGuard 控制哪些设备能连入内网 Portal，可以给负责网络准入的运维 Resident 挂一块设备管理 Watchboard——面板通过只读脚本拉取所有已登记设备清单和在线状态；**想新增或撤销某位同事的接入设备时，点按钮生成结构化请求发进 Chat，由运维 Resident 核验后通过 SSH 更新网关并回刷状态**，全程不在 Portal 里存 WireGuard 私钥，既直观又安全！

### 想给自己的某个后台 Resident 也装一块 Watchboard？
直接把需求告诉你的 **`Ask Me Anything`** 或 **`Portal 开发`**，说一句：“帮我给 `<目标 Resident ID>` 按共享技能 `create-resident-watchboard` 装一个 Watchboard 面板，我要能看它的运行状态、改它的配置，并加一个一键触发按钮。”

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的 Watchboard 目录结构与安装约定</summary>

- Watchboard 文件保存在目标 Resident 自有 Workspace 的 `watchboard/` 目录下：
  ```text
  watchboard/
  ├── README.md          # 目录说明
  ├── watchboard.yaml    # 展示清单（title、description、layout）
  ├── agent.yaml         # 脚本清单（entrypoint、configs、status_path、commands 白名单）
  ├── config/config.yaml # 可在面板在线编辑的配置文件
  ├── src/main.py        # 确定性入口脚本
  └── state/status.json  # 脚本写出的最新状态投影
  ```
- 安装事实由所属 Lineage 中的面板标识事件源，以及每条白名单命令对应的手动事件源 + `RunScript` Effect 共同表达；Portal 只允许运行 `agent.yaml` 中显式声明的命令。
- 如需进阶定制专用界面，可通过 `watchboards/` 服务端接入点与前端 `PortalWatchboardApplications.register` 注册专用应用（如 `telepus-channels`、`wireguard-device-manager`）。

</details>

---

**后台自动化已经稳稳跑起来了！**  
接下来看整套 TFI Portal 最具想象力、也最“科幻照进现实”的部分——如何让 Portal **自己修自己的 Bug、给任意团队长出专属前端页面，以及用多 Agent 协作把科研和研发变成复利资产** 👉 **[4C. 日常协作实践（下）：自我迭代、个性化投影与多 Agent 深度协作](04c-self-evolution-and-multi-agent.md)**！
