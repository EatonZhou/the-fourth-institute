---
kb_id: decision_82deabe891a5
type: decision
project: AI员工
created_at: '2026-11-03'
version:
  number: 6
  created_at: "2026-11-03"
  created_by:
    user: ""
    agent: "resident_2546a3558662"
  updated_at: "2026-11-05T07:22:17Z"
  updated_by:
    user: ""
    agent: "resident_d4ae291dbb98"
importance: 5
ai_generated: true
links:
  source: []
  related:
  - plan_9c8df049cf09
  - thinking_ecb9709daa08
  - decision_71ba0494b93e
  - decision_9d15ae2053c4
  supersedes: []
  derived_from: []
---

# Map：Lineage 探索、介入与执行回执

探索前沿属于原生工作区。Lineage 在 HATG 的 Context、Workspace 旁提供“Map”页签；Project 在研究地图的探索图层中呈现方向、负责团队、工作线与 Map 节点。两个尺度都以可操作的图为主界面，选中节点后在侧边读取详情。它让人保留问题、判断依据与下一步，在多条工作线之间选择介入位置；原任务系统继续拥有执行、权限和结果。

## 名称与入口

面向用户的功能名称在中文和英文界面均为“Map”；需要区分范围时使用“Lineage Map”或“团队 Map / Team Map”。图中的探索入口称为“Map 节点 / map node”，新增、更新与保存操作针对节点。Project 的研究地图继续保留其研究方向含义，探索图层入口显示“Map”。

现有 `frontier` 视图值、URL 参数、共享状态键与数据 schema 保持稳定；名称调整不迁移业务数据、不改变历史链接及来源身份。界面、可访问名称与中英文词典使用一致名称。

## 数据与职责

Lineage 的共享状态单元 `exploration.frontier.v1` 是探索种子的唯一维护入口，schema 为 `tfi.exploration-frontier.v1`，items 为入口数组。每个入口有单元内稳定 id、title、line、progress、reason、next、sources、attention、owner、parent、relation、closed、updated_at。id 是局部身份，不登记为新资源。sources 是原资源地址，入口不复制来源正文。用户填写的判断向 Lineage 共享，不能保存超出该范围的私密正文。页面用当前 actor 的 ResolveResource 逐项核对来源，失败时隐藏该入口的内容及相关关系；权限错误不转为最近成功的缓存。用户打开来源时再由资源服务鉴权。

attention 分为 decision（需要决定）、optional（可以介入）、explore（留待探索）。它不创建审批、不暂停或更改已有业务执行。工作状态从 GetInputState 读取，已收到回复标为“已有回复”，不能推断为目标完成。已收束、取消及已有回复的入口进入结果与历史，保留原来源与对话入口。没有关联执行的来源暂不自动推断完成，由作者更新 closed。

同一目标更新原 id。完全相同标题与来源的新入口被拒绝。不同目标可以保留独立入口，parent/relation 表达发展、依赖与汇合；节点、关系与详情共享同一数组。个人稍后关注由 PortalPageState 保存，不写共享状态，不改变执行要求。

## 并发与投递

保存通过 UpdateSharedState 的 expected_value 比较整个单元。并发不匹配时保留编辑草稿，提示刷新核对。单元内容限制在 60 KB 以下，超过时明确拒绝，不静默截断。当前视图适合小范围工作前沿；扩大容量应另行设计分页存储，不能无限增大此单元。

确认交给 Agent 时，先重新核对来源权限和版本，再用 CAS 保存不可变 dispatch：owner、message_id、text、created_at。之后 DeliverMessage 使用同一个 message_id 与 idempotency_key。回执丢失和多客户端重试复用这次请求，不能重复启动。投递失败保留该请求供重试；执行失败保留原输入状态与对话。新目标以新 Map 节点或分支表达，不覆盖旧投递。提交与执行结果分开显示，不以摘要猜测完成。

## 画布与聚合

Lineage 画布从团队展开工作线，再展示探索问题。发展、依赖与汇合是问题之间的语义边；工作线归组边只表达组织关系。来源与下一步在选中问题后的详情面板阅读，编辑、稍后关注及真实投递仍使用同一入口。没有已整理 Map 节点时，画布保留真实团队节点与创建入口，不生成虚构问题。

画布使用本站 D3 引擎，继承 Portal 字体、主题颜色与工具栏尺度。读者可平移、缩放、适应全图、搜索定位、聚焦相邻节点、收起工作线，通过缩略图移动视野。拖动位置、撤销与恢复自动布局只改变个人视图，由 PortalPageState 保存，不修改探索关系或研究地图的正式布局。缩小时隐藏辅助文字，标题与完整内容可通过缩放和选择阅读；键盘支持节点选择及画布缩放、适应与退出聚焦。

Project Research Map 的 Frontier 图层保留正式 goal、directions、方向关系及团队关联，沿团队展开工作线与问题。一个团队负责多个方向时使用同一个团队节点连接多个方向，同一 Map 节点只出现一次；不能把团队的每个 Map 节点当作方向的直接产出。方向节点详情可回到原生研究方向管理，退出图层恢复研究地图。地图回放时不混入当前 Map 节点。聚合从 GetResearchMap 和 GetProject 的正式团队列表发现 Lineage，部分团队读取失败明确提示。没有可展示 Map 节点且未关联研究方向的团队收拢成一个浏览入口，避免空团队把全图拉长；仍保留其团队链接，不把读取失败表述为业务为空。

读者刷新时核对来源与执行状态，显示核对时间。两个入口共用图形组件与数据模型，实例独立持有表单、来源、筛选、缩放和选择；销毁时清除监听及尺寸观察器，旧请求不能修改新视图。项目聚合以 Lineage ID 与局部 Map 节点 ID 组合识别条目。来源不可读时隐藏内容及相连关系。图是这些已核实对象的表达，不新增执行或知识权威。

原 `/frontier` 链接只导航到 `/lineage?lineage=<ID>&view=frontier` 或 `/projects?project=<ID>&view=map&frontier=1`，不再提供独立页面。

首版由用户及团队主动整理内容，不启动自动生成或后台研究目标。所有修改和读取通过已有 HATG ISA，不增加数据库 schema，不改变消息或任务完成语义。
