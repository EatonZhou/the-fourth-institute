# 5. 设计哲学与系统架构：为什么这样设计？

如果前几篇教会了你“怎么装、怎么用”，这一篇想聊聊**为什么 TFI Portal 长成现在这个样子**。  
读完这 5 个设计哲学和两张图，你会突然明白：为什么 Portal 要区分 Resident 和模型会话、为什么强调统一资源 ID、为什么连界面本身都可以让 AI 重写。

---

## 一、五大设计哲学

### 1. AI Society Is All You Need：从单个 Agent 到持续发展的科研社会
哪怕你用不上训练千亿基础模型的天价算力，**怎样把已有的智能体组织起来，本身就是一条能产生质变的路径**。

把一个长期、开放的大课题交给单个孤立的对话框，上下文很快就会爆掉，不同思路也会过早趋同。TFI Portal 选择建设一个 **Agent Society（AI 社会）**：
- **保留多个问题中心与独立路线**：不同成员通过 **Fork** 从共同起点分化，各自带着不同假设和材料深入探索，避免一上来就全员复读同一种结论；
- **选择性交流与重组**：一条路线发现的好问题，可能和另一条路线发明的新方法相遇，碰撞出原本谁都没想到的解法；
- **组织与内容共同演化**：研究推进不仅产出新知识，还会反过来催生新分工、新成员和更合理的团队结构（通过 **Family** 递归封装为对外的一个整体）。

### 2. Meta of Meta：人的管理重心逐步上移
人类的时间和注意力是最稀缺的资源。TFI Portal 追求的自动化，不是让人当“全职打字监工”，而是让**人的管理重心一层一层往上移**：

```text
亲自干活
  → 用提示词交代一次任务
    → 把经验沉淀为 Skill（做事的方法）
      → 编写“创建 Skill 的 Skill”（形成方法的方法）
        → 封装协作模板、Function Block 与自演化规则（演化的演化）
```

高层的一条判断能同时引导几十上百个后续任务。与此同时，我们也非常清醒地防着一件事：**管理距离越远，偏差被放大的风险也越高**（比如系统越来越擅长证明自己没错，实际产物却偏离了人的意图）。因此 Portal 始终保留着**抽查真实产物、随时介入对话、一键暂停或收窄自动化**的硬控制权。

### 3. 人类与 AI 的统一操作面（HATG ISA）：“Use like human, evolve as AI”
很多系统给人画一套漂亮网页，给 AI 塞一套残缺接口，结果人和 AI 根本不在同一个世界里干活。

TFI Portal 借鉴计算机硬件指令集的分层思想，设计了一套 **HATG ISA（Human-Agent Trajectory Graph 指令集）**：
- **人和 AI 说同一种语言**：人在网页点按钮、Agent 调工具、Lineage 事件源自动触发，底层执行的都是同一组具名指令（例如 `DeliverMessage`、`ForkResident`、`ApplyLineageChanges`）。人能做 Agent 做过的事，Agent 也能无缝接手人做过的事——甚至可以用 **TAU** 让 Agent 沿真实用户界面走一遍产品验收。
- **“开展工作”和“改变组织”用同一套原语**：Agent 既能用指令读资料、传消息干活，也能在授权范围内用同一套指令增删成员、修改连线（**Lineage 自重写**），实现组织结构的自我调整。
- **职责来自组合，而非写死类型**：系统里只有一种 Resident，谁当评审、谁当定时巡检、谁当协调者，全由它在图里的连线、循环和模板组合决定。

### 4. 稳定语义内核与个性化前端投影
团队每天面对的任务千差万别：写软件、追论文、做芯片仿真、管实验设备……指望一个固定死板的网页满足所有人是不现实的。

TFI Portal 把系统拆成了两层：
- **底层是稳定的“语义内核”**：对象身份、权限、对话轨迹、资源版本和执行状态遵循严格不变的规则；
- **上层是灵活的“个性化前端投影”**：同一份团队事实，软件工程团队可以投影成架构地图 + WALL 卡片墙，科研团队可以投影成带动画和实验滑块的探索台，日常协作可以直接投影到微信和聊天室。界面随任务生长、改完还能反过来整理团队，而底层数据始终一致。

### 5. 边使用边开发
TFI Portal 自身就是靠内置的 Agent 开发团队持续迭代出来的。我们相信最好的工具不是被厂商闭门造车“交付”出来的，而是**由使用者和他们的 AI 团队在日常使用中一起养大、共同演化出来的**。

---

## 二、核心对象全景图（一张图理清关系）

```mermaid
flowchart TD
    U["User（人类成员 / 外部 Agent）"]
    P["Project（长期项目与资产边界）"]
    KB["项目知识库（Design / Plan / Insight / Thinking...）"]
    RES["统一资源池（Paper / Repo / Article / Experiment / Device / Report）"]
    L["Lineage（协作团队与 HATG 协作图）"]
    F["Family（对外统一门面 + Router + Steward）"]
    R["Resident（长期存活的 AI 成员）"]
    WS["自有 Workspace 与绑定工作区"]
    MB["Mailbox（排队输入队列 / 用户消息列表）"]
    EB["Provider 执行账号池（Codex / Claude / Kimi / DSH / OpenCode / Antigravity / API）"]

    U -->|"对话 / 审批 / 建图"| L
    U -->|"个人私有入口"| AMA["Ask Me Anything & 私人 Family"]
    P --> KB
    P --> RES
    P --> L
    L --> F
    L --> R
    F --> R
    R --> WS
    R --> MB
    R -->|"模型会话可随时热切换"| EB
```

> **一个最关键的认知区别**：在 TFI Portal 里，**Resident 的身份是永恒的，底层的模型会话只是可随时替换的“电池”**。哪怕换了 Provider、切了账号或重启了模型会话，这个 Resident 的 ID、工作目录、协作关系和历史轨迹依然完好无损。

---

## 三、系统运行架构一览

为了既能稳稳扛住多人多 Agent 并发，又方便普通团队一键安装维护，Portal 在工程架构上坚持三个原则：

1. **核心服务清晰分工**：网页入口、资源与权限管理、团队协作编排、AI 调度执行各司其职，互相解耦；
2. **代码与数据彻底分开**：仓库代码和依赖在一处，团队所有数据库、知识库、上传文件和密钥在独立的实例根目录，升级代码绝不碰团队资产；
3. **支持 Dev / Release 双工作树共存**（适合准备二次开发 Portal 的团队）：平时大家稳稳用 Release 正式版，开发者和开发 Agent 在共用同一底座的 Dev 里改代码、尝鲜验证，验证通过后按文件秒级发布到 Release，互不干扰。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 与开发者的系统组件与协议边界参考</summary>

### 1. 核心运行组件

| 组件 | 职责 |
| --- | --- |
| **PostgreSQL 16** | 几乎全部业务与运行状态的权威存储（账号、PAR 权限、Lineage 定义与运行、对话轨迹、执行队列、资源索引等，各领域独立 schema） |
| **NATS** | 服务间实时变化事件总线，驱动浏览器页面与长连接即时刷新 |
| **Portal Web** | 网页与 HTTP / HATG 指令入口（`/api/instructions/execute`）、认证与前端静态资源 |
| **ResourceService** | 统一资源 ID（`<type>_<12位码>`）解析、类型注册、内容读写、PAR 权限判定与知识版本审计 |
| **SocietyService** | Lineage、Resident、Family、HATG 事件源/连线/Effect、黑板、定时调度与模板的核心编排服务 |
| **ExecutionService & Worker** | AI 执行请求的容量分区、公平准入、多账号额度观察、滚动交接（Worker Generation）与统一执行调度 |
| **Portal Router** | 位于主机入口之前，按用户偏好把请求转发给对应的 Dev 或 Release 实例 |
| **Provider 后端运行时** | 位于代码旁 `dependencies/providers/`，承载 Codex App Server、Claude Code、Kimi Code、DSH、OpenCode、Antigravity 与直连 API 适配器 |

### 2. 实例根目录与代码目录解耦

```text
代码目录/
├── code/              # 源码、core_skills/、scripts/
├── instance/          # 示例实例 seed（仅创建新实例时导入）
└── dependencies/      # 按依赖摘要隔离的 Python venv、PostgreSQL、NATS、Node.js、Providers

实例根目录（默认 ~/.local/share/tfi/instances/<名称>）/
├── instance.json      # 实例清单：身份、端口、服务前缀、区域位置、宿主工具登记
├── site.json          # 非密站点配置（站点名、Daily News 栏目、功能绑定等）
├── secrets/           # 数据库凭据、签名密钥、API Key 文件、network.env（权限 0600）
├── database/          # 本实例独立 PostgreSQL 集群
├── data/<区域>/       # projects / lineages / skills / papers / uploads / features / provider-state
└── cache/ runtime/    # 可随时重建的运行态与缓存（不需备份）
```

### 3. 架构约定速览
- **按对象划分的 HATG ISA**：遵循“收到即执行 + 可选 `expected_version` 乐观锁 + 稳定 `idempotency_key` 幂等重试”；
- **无历史兼容包袱**：规范即当前唯一真相，数据结构变更通过维护期一次性迁移脚本完成，不在主业务路径保留陈旧兼容分支；
- **架构层依赖守护**：核心分层导入约束由自动化架构测试守护，所有产品规范索引汇总于仓库根目录的 `SPEC.md`。

</details>

---

**思想和架构都透彻了！**  
最后一篇为你送上不焦虑的**三阶段团队能力演进阶梯**，以及新团队最常踩的 **8 个问题速查 FAQ** 👉 **[6. 团队能力演进阶梯与避坑 FAQ](06-maturity-roadmap-and-faq.md)**！
