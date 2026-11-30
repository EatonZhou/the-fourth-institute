---
kb_id: decision_66f5be947b67
type: decision
project: AI员工
created_at: '2026-11-07'
version:
  number: 12
  created_at: "2026-11-07"
  created_by:
    user: ""
    agent: "resident_7fdebb465cdf"
  updated_at: "2026-11-30T04:31:33Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 7
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/channel.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/telegram_presentation.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/weixin_adapter.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/router_core.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/portal_client.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/telegram_adapter.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/telegram_format.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/router_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/telepus/cli.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/telepus/test_telepus_bridge.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/personal_ama.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/personal_assistant.py
  related:
  - decision_692a484e9bea
  - decision_328fb2548b8f
  - decision_9ad68dd077d4
  - decision_bd5217d08c09
  - decision_44cf587c1721
  - decision_8fe87d812a4c
  - decision_c524c775e0be
  supersedes: []
  derived_from: []
metaness: 2
---
Telepus 把 Telegram 用户的消息交给这位用户在 Portal 中的个人助手门面，再把门面上的回复发回 Telegram。选人、改派和成员协作都由用户私人 Family 完成；Telepus 只负责身份对应、消息进出、格式转换和少量会话控制。用户需要直接找某个 Resident 时，可以按 Resident ID 精准路由。

联系人登记、Contacts 界面、管理员代绑和服务开关见 decision_692a484e9bea；私人 Family 与个人助手入口见 decision_328fb2548b8f 和 decision_bd5217d08c09；门面的转交、引用直交与回复投影见 decision_9ad68dd077d4。

渠道无关的 `router_core` 拥有目标模式、Portal 投递、输入跟踪、回复读取、问题会话和历史取数；各渠道的呈现与适配对象拥有平台连接、消息格式和交互方式。Telegram 与微信共享核心，各聊天独立保存游标及对应关系。微信扫码绑定、文字命令和发送额度见 decision_e1f177f05e4c。

## 两种目标

每个 Telegram 聊天在任一时刻处于下列一种目标模式，模式保存在桥接数据库的聊天状态中：

| 模式 | 消息发给谁 | 进入方式 |
| --- | --- | --- |
| 个人助手（默认） | 联系人对应 Portal 用户的个人助手门面 | 新聊天；`/home` |
| 精准路由 | 用户指定的一个 Resident | `/route <resident_id>`，或发送只含一个 Resident ID 的消息 |

精准路由一直保持，直到用户发送 `/home` 或进入另一条精准路由。目标被删除或失去访问权时，Telepus 提示目标不可用并回到个人助手模式。

Telepus 不做目标推荐，不浏览 Resident 目录，也不按话题替用户切换目标。个人助手模式的手机消息由门面按 [手机助手设计](/r/decision_d09c55133f12) 直接交给个人 Family 的手机助手；问答和引用交给原成员，均跳过 Router/steward 选人。网页 Solo/Mute 不影响手机消息；Solo 切换后，Telepus 在下一条实际投递的手机请求中提示一次，并说明 `/route`、`/home` 用法。

## 门面的查找

个人助手门面来自用户的个人助手入口关联（命名空间 `lineage-workbench.personal-assistant`，键 `primary`），网页导航和全局章鱼按钮读的也是这条关联。Portal 提供只读函数 `personal_ama.personal_assistant_target(username)`，按与网页导航相同的条件校验：

1. 读取该用户的关联，取 `resident_id`（门面）和 `lineage_id`。
2. 以该用户身份 `GetResident` 门面，确认可读，并且属于关联中的 Lineage。
3. 通过时返回门面 ID、Lineage ID 与标题；关联缺失或校验失败时返回空。

Telepus 在每条个人助手模式的消息到达时调用一次，不缓存门面 ID，因此 Portal 重新初始化个人助手或更换门面后，下一条消息立即使用新门面。关联缺失时，该函数调用一次与网页相同的幂等补建 `personal_ama.provision_account(username)`（同一用户 10 分钟内只试一次），然后重读；仍为空时 Telepus 回复“个人助手尚未就绪”，并提示可以用 `/route <resident_id>` 直接联系某个 Resident。Telepus 不自己创建 Resident，也不按 Lineage 标题或其他规则猜测个人入口。

## 消息进入 Portal

1. 长轮询从 Telegram 取得新消息，已处理的 update 记入 `processed_updates`，重复 update 不再投递。
2. 按发信人的 Telegram 数字 ID 查联系人表，得到 Portal 用户；没有对应时回复未授权说明（decision_692a484e9bea）。
3. 回复某个待答问题的消息作为该问题的自填答案（见“问答卡片”）；以 `/` 开头的消息按“命令”一节处理；只含一个 Resident ID 的消息切换到精准路由；其余消息按当前模式确定目标 Resident：个人助手模式为门面，精准路由模式为指定 Resident。
4. 以该 Portal 用户为 caller，调用 `DeliverMessage(resident_id=<目标>, activation_policy=enqueue_and_trigger)`。消息 ID 由 Telegram 的聊天 ID 与消息 ID 确定性生成，并作为幂等键，进程重启后重放同一 update 不会产生第二条输入。消息中的图片先存入 Portal 上传目录，以 `[image: <路径>]` 附在文字后；目标能否接收图片由门面和成员的媒体能力决定。
5. 用户在 Telegram 中“回复”Telepus 发出的某条消息时，Telepus 按消息对应表找到这条 Telegram 消息所显示的 Portal 消息，在投递中带 `quote: {message_id}`，与网页上的引用相同。门面据此把这条消息直接交给写原回复的成员（引用直交），用户无需知道成员 ID。被回复的 Telegram 消息没有对应的 Portal 消息时，按普通消息投递。
6. 投递成功后，Telepus 记下这条输入（聊天、目标 Resident、Portal 消息 ID、对应的 Telegram 消息 ID、文字摘录），并简短回复“已收到。”或“已发送到 <目标标题>。”。门面原消息转交成员后会结束自己的排队，这只表示已转交；实际进度和回复由后面的回复读取得到。

所有 Portal 调用都经签名的 HATG ISA，入口为 `web`，权限按这位用户自己的表项判定。个人 AMA 及其私人 Family 只对所有者可见，所有者本人可以完整读取门面对话。Telepus 不导入 SocietyService、ResourceService 等 Portal 内部服务，也不以 Telepus Resident 或其他身份代发、代读。

## 回复回到 Telegram

回复刷新服务（`telepus-portal-refresh`）每隔几秒处理一遍有目标的聊天：

- **事件游标。** 每个聊天为当前目标保存一个事件游标。首次投递到某个目标时用 `GetConversation` 取得 `cursor`；之后每轮以 `WatchConversationEvents(after_cursor=<游标>)` 读取首批事件后关闭订阅，处理完再保存最后一个游标。事件只用于两件事：发现变化，以及取得目标主动发给这位用户的消息。
- **本聊天输入的回复。** 对本聊天尚未结束的输入，Telepus 调用 `GetInputState`（沿门面转交链给出实际成员的状态）。输入进入终态后，以 `GetConversation(input_message_id)` 读取门面对话中这条输入下的投影，按输入状态给出的回复消息 ID 取出最终回复发送，然后把这条输入记为已结束。事件游标有变化时立即检查，否则每 20 秒复查一次，事件语义变化时回复仍能到达。
- **主动消息。** 门面或目标 Resident 发给这位用户、不属于任何输入的消息，例如 Steward 通过门面提出的组织变更方案，以“📨 发送者”开头发出。
- **不推送的内容。** 用户在网页上发出的输入及其回复留在网页，不推送到 Telegram；需要时用 `/history` 拉取。
- **成员标题。** 门面投影的回复带有承接成员的归属，Telepus 以成员标题（粗体）作为每条回复的第一行；多个成员并行回答时每条回复独立发送。
- **只发一次。** 每条 Portal 消息在发送前登记到本聊天的已发送表；`/refresh` 与刷新服务同时读到同一回复时也只发一次。
- **分段与附件。** 长文本按每段最多 3000 个字符分段；回复中的图片、文件和 Markdown 链接到的资源或 Workspace 文件生成下载按钮，点按后由 Telepus 以当前用户身份读取并在后台发送文件，显示进度。
- **消息对应。** 每发出一段，Telepus 在消息对应表中登记“Telegram 消息 ID → Portal 消息 ID”，供后续引用使用。
- **失败与取消。** 输入以失败或取消结束且没有回复时，发送一条说明，内容取自输入状态中的失败原因。

刷新前重新按联系人表确认 Telegram 用户仍对应同一 Portal 用户；联系人已删除或改绑时，该聊天停止刷新，结果记为 `unbound`，不以旧用户身份读取 Portal。

Resident 用 `DeliverMessage(user_id=...)` 发给用户 Mailbox 的消息不经过 Telepus，仍在 Portal 的 Mailbox 中阅读。

## 等待提示与消息来源

本聊天最早的未结束输入超过 `deployment.telepus.still_working_after_seconds`（默认 300 秒）且还没有回复时，发送“⏳ 仍在处理，回复后会发给你”。自用户上一条消息起最多发送一次；新消息重新计时。`telepus/waiting.py` 在桥接 `meta` 表保存计时与发送状态，用每聊天事务锁协调刷新进程，服务重启不会重新发出已发的提示。微信共用这套规则，发送还受预留通知位限制（decision_e1f177f05e4c）。

Telepus 通过可信 `InstructionContext.channel` 标明 Telegram 入口，输入消息保存 `origin.channel: {kind: telegram}`（decision_ae422b92c6f3）。指令参数与消息正文不能指定来源；发送者仍为绑定 User，权限与授权语义保持。Family 转交沿用原请求的渠道，接收者的发送者说明提示简短回复及手机消息的限制；Chat 作者旁显示 Telegram 标记。历史输入保留原签名，不回填渠道字段。

## 格式转换

Chat 页面的回复是 Markdown，Telegram 只支持少量 HTML 标签。Telepus 以 Telegram 的 HTML 模式发送，转换规则如下：

| Chat 页面 | Telegram |
| --- | --- |
| 标题、`**粗体**` | `<b>` |
| `~~删除线~~` | `<s>` |
| `> 引用` 块 | `<blockquote>` |
| 列表项 | 以 `•` 开头的行 |
| 行内代码、代码块 | `<code>`、`<pre>` |
| 表格 | 按列对齐的等宽 `<pre>` 文本 |
| 链接 | `<a>` |

其余字符按 HTML 转义。分段时在行边界切开，代码块跨段时在前一段末尾补上结束围栏、在后一段开头重开，每段都能单独正确显示。Telegram 拒绝某段 HTML 时，该段改以纯文本重发。

## 问答卡片

Chat 页面中的问题集（消息的 `async_questions` 部分）在 Telegram 中逐题作答：

1. 回复中带有未关闭的问题集时，Telepus 在回复之后发出“❓ 问题 1/N”及题目，每个选项一个按钮，另有“« 上一题”和“不再回答”。问题没有选项时，用户“回复”这条提问消息即填写答案；有选项的问题也可以用回复写自填答案。
2. 每答一题，Telepus 原地编辑这条提问消息，换成下一题；答完最后一题后，以问题集给出的 `answer_message_id` 作为消息 ID，向同一 Resident 投递回答（文字摘要加 `async_question_answer` 部分，逐题列出 `question_index` 与答案），提问消息改为“✅ 已提交回答”及摘要。这条回答作为本聊天的输入继续跟踪，后续回复照常发回。
3. 用户点“不再回答”时，Telepus 调用 `AnswerResidentRequest` 以 `cancel` 关闭问题集，提问消息改为“已关闭”。
4. 带权限请求（`credentials`）的问题列出所请求的权限节点与资源。用户直接向 Resident 作答且选择“同意交出这些权限”时，回答携带这些临时凭证；门面上展示的成员问题集不能借出权限，只提供“不交出”，用户需要授权时用 `/route` 直接联系该成员或在网页上作答。

答题进度保存在桥接数据库的问题会话中，进程重启后可以接着答。同一问题集在一个聊天中只开一个会话。

## 按需查看完整对话

用户在网页上与门面或精准路由目标的往来不主动推送，网页端大量工作时手机不会被刷屏。需要在手机上接着网页的话题时，用户发送 `/history` 主动拉取：

- `/history` 读取当前目标（门面或精准路由 Resident）最近 3 轮对话，不区分这些消息来自网页还是 Telegram；`/history <n>` 指定 1 到 10 轮。一轮是一条用户输入及其最后一条文字回复，按时间从旧到新排列，每轮一条 Telegram 消息。
- 读取使用 `GetConversation(history_limit)`，窗口按要显示的轮数放大（每轮约 40 条消息，最多 1000 条）；门面对话本身已按私人 Family 的投影规则包含 Familize 之前的 AMA 历史，Telepus 原样展示。
- 为避免一次占满屏幕，每轮标注时间与来源（网页或 Telegram），输入带引用时显示被引用内容的摘录；输入摘录前 200 个字符，回复摘录前 1000 个字符并以承接成员标题开头。被截断的轮次附“展开”按钮，点按后按分段规则发送该轮全文；最早一轮附“更早”按钮，继续向前翻页。
- 拉取到的回复同样登记进消息对应表，用户可以在 Telegram 里直接“回复”其中一条网页上的回复，门面按引用把后续消息交给原成员，话题由此转到手机上继续。
- `/history` 只读，不移动回复刷新的事件游标，也不改变推送范围。

## 命令

| 命令 | 个人助手模式 | 精准路由模式 |
| --- | --- | --- |
| `/start`、`/help` | 说明当前模式和可用命令 | 同左 |
| `/home` | 已在个人助手模式时说明当前目标 | 回到个人助手模式 |
| `/route <resident_id>` | 切换到精准路由 | 切换到另一个 Resident |
| `/where` | 显示“个人助手 · 手机助手” | 显示已选目标 Resident ID |
| `/queue` | 列出本聊天尚未结束的输入及其状态（`GetInputState`，沿转交链给出实际成员的状态） | 显示目标 Resident 的队列，可删除、置顶或插入当前工作 |
| `/stop` | 对本聊天尚未结束的输入逐条 `CancelInput`；门面撤回排队中的转交，停止正在执行的副本 | 停止目标当前任务并清空队列；`/stop current` 只停止当前任务 |
| `/now <补充内容>` | 不提供；补充内容直接作为普通消息发给门面 | 插入目标正在进行的工作（`inject_active_turn`） |
| `/refresh` | 立即执行一次回复读取 | 同左 |
| `/history [n]` | 拉取门面最近 n 轮完整对话（含网页端） | 拉取目标 Resident 最近 n 轮对话 |

`/help`、`/start`、`/where`、`/home` 根据本地聊天状态生成说明，不读取 Portal。`/help`（以及新聊天的 `/start`）明确手机助手直连规则，并给出完整使用说明：怎样发消息和精准路由、怎样引用、怎样回答问答卡片、怎样查看网页上的对话，以及全部命令。桥接服务启动时用 `setMyCommands` 向 Telegram 登记同一组命令，用户输入 `/` 即可从菜单选择；登记失败时只记录日志，`/help` 照常可用。未知命令回复“发送 /help 查看可用命令”，不投递给 Resident。

## 桥接数据

桥接数据库位于 Telepus schema（`TELEPUS_DATABASE_SCHEMA`，默认 `telepus`），由桥接程序维护：

| 表 | 内容 |
| --- | --- |
| `chat_state` | 聊天 ID、Telegram 用户、Portal 用户、模式（`assistant`、`exact`）、精准路由的目标 Resident ID、正在跟踪的 Resident 及其事件游标 |
| `telegram_inputs` | 本聊天发出的每条输入：目标 Resident、Portal 消息 ID、Telegram 消息 ID、摘录、是否已结束 |
| `delivered_messages` | 已发到本聊天的 Portal 消息，保证每条只发一次 |
| `message_links` | Telegram 消息 ID 与 Portal 消息 ID 的对应，供引用 |
| `question_sessions` | 在 Telegram 中作答的问题集：问题、已答内容、当前题号、能否借出权限、提问消息 ID、状态 |
| `callback_tokens`、`attachment_deliveries` | 按钮回调（含 `/history` 的展开与翻页）与附件发送 |
| `processed_updates`、`audit_events` | 去重与审计 |

审计不保存消息正文、引用内容或附件路径。收到消息时记一条 `message_received`，只含聊天类型、长度、是否命令及命令名（仅限 `/` 加小写字母的命令名）、是否回复了某条消息（`has_reply`）、正文是否带了引用块（`quote_text`）、各类附件的个数和平台消息 ID，用于排查；需要原文时以 Portal 中的消息为准。

门面 ID 不落库，每次从关联读取。联系人表由 Portal 写入，桥接只读（decision_692a484e9bea）。schema 版本记录在 `meta` 表，版本 7 按下述升级流程自动转为 8，其他不一致的版本拒绝启动。

## 代码与服务

Telepus 是 Portal 代码的一部分，全部位于 `management_portal/features/telepus/`：`router_core` 处理消息、命令、问答卡片与 `/history`，`portal_client` 发出全部 Portal 调用，`telegram_adapter`、`telegram_client`、`telegram_format` 负责 Telegram 收发与格式，`router_store` 维护桥接数据，`cli` 提供服务循环和 Watchboard 命令。三个服务 `telepus-telegram-router`、`telepus-weixin-router` 与 `telepus-portal-refresh` 由 Telepus 包的 `feature.py` 声明启动模块及服务依赖。部署控制面从已安装功能的清单读取服务，仅启动实例已登记的组件；发布修改了它们导入的模块时，Portal 按已加载模块记录自动重启处于启用或运行状态的服务，已关闭的服务保持关闭。测试为 `tests/features/telepus/test_telepus_bridge.py` 与 `test_telepus_bridge_store.py`，用 Portal 测试库中每个用例独立的 schema。

## 职责划分

- **Portal 负责**个人助手的初始化与入口关联、门面的选人与转交、成员执行、门面对话投影、问题集的回答与关闭，以及全部权限判断。
- **Telepus 负责**Telegram 连接、联系人对应、目标模式、消息与回复的格式转换、问答卡片的逐题交互、按聊天的游标与消息对应表。
- **Telepus Resident**（`resident_7fdebb465cdf`）维护桥接程序；它不在消息路径上，用户要找它时用 `/route resident_7fdebb465cdf`。

## 失败与恢复

| 情况 | 表现 | 处理 |
| --- | --- | --- |
| 个人助手尚未就绪 | 补建一次仍无门面，回复说明 | 稍后重发，或用 `/route` 直接联系 Resident |
| 投递被拒或服务不可用 | 回复错误，不换 caller 或目标重试 | 用户重发；同一 Telegram 消息重放沿用同一幂等键 |
| 精准路由目标被删除或无权访问 | 提示目标不可用并回到个人助手模式 | 重新 `/route` |
| 刷新服务中断 | 回复暂时不到达 | 恢复后从保存的游标与未结束输入继续，中断期间的回复按顺序补发 |
| Telegram 发送失败 | 未送达的回复撤销已发送登记，所属输入重新打开，事件游标退回，未送达的提问作废 | 下一轮自动重发未送达的部分；已送达的不重复 |
| 联系人删除或改绑 | 停止刷新，新消息按新绑定处理 | 无需处理 |

## 升级

桥接 schema 版本为 8。新代码首次读到版本 7 时，在 schema 专属事务锁下增加微信账号、扫码会话、待发队列和平台 ID 对应表，并给聊天记录加渠道列与发送额度字段，最后保存版本 8。原 Telegram 聊天、输入、消息对应和游标保持；多个服务并发启动时只有首个事务执行升级。已经是版本 8 时直接使用，其他不一致的版本拒绝运行。发布的正常服务重启完成升级，无单独停服迁移脚本。
