---
kb_id: decision_c54e68a82d7a
type: decision
project: AI员工
created_at: '2026-10-18'
version:
  number: 23
  created_at: "2026-10-18"
  created_by:
    user: ""
    agent: "resident_7765faecc45a"
  updated_at: "2026-11-29T07:28:59Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 5
ai_generated: false
links:
  source: []
  related: []
  supersedes: []
  derived_from: []
---
# HATG ISA：Mailbox 指令

Mailbox 指令读取和整理两种收件：User 的 Mailbox 列出这位用户的对话和通知，Resident 的 Mailbox 保存它还没处理的请求、群体与 info。两种 Mailbox 的模型、页面和未读规则见 decision_15f7df737ed5。所有指令共同遵守的调用格式、执行流程和错误语义见 decision_898b8911a2ff；停止一条消息（包括撤回等待中的消息）用 Resident 执行类的 `CancelInput`（decision_2a3ff353165c）。

## 操作的对象

- **User Mailbox**：一位用户的收件索引，分“对话”和“通知”两栏。每个条目是一段 Resident 对话、一个聊天室或一条通知，带条目键 `key`、未读状态、置顶状态和版本 `version`。消息本身留在各自的对话里。条目的已读、置顶与清理状态保存在每位用户的 Portal 偏好中，由 Portal Web 执行；通知由 SocietyService 保存，并投影到接收者 Mailbox 的“通知”栏。
- **Resident Mailbox**：一个 Resident 还没处理的收件：队列中的请求和群体按处理顺序排列，等待中的 info 随下一条请求送达（concept_43c793b4f3ab）。它由 SocietyService 保存；节点对话框的 Mailbox 栏显示它（decision_15f7df737ed5）。
- **群体消息**：把几条等待消息合并成的一条输入，作者是 Mailbox，按顺序引用成员原文。
- **个人 Todo**：User 的待办清单，显示在 User Mailbox 中，不是对话消息，不会启动 Resident 工作。

## 按参数分流的指令

`GetMailbox` 和 `ClearMailbox` 同时覆盖两种 Mailbox：`resident_id` 与 `user_id` 必须且只能给一个。两种 Mailbox 由不同服务保存，指令声明用 `argument_owners` 写明带 `resident_id` 的调用由 SocietyService 执行，带 `user_id` 的调用由 Portal Web 执行（decision_898b8911a2ff）。`user_id` 是调用者自己时操作的就是自己的 Mailbox；默认方案要求对这个 User 账号有 admin，每位 User 对自己的账号有 admin。

## 指令一览

| 指令 | 改变状态 | 作用 | 默认方案要求 |
| --- | --- | --- | --- |
| `GetMailbox` | 否 | 读取一个 Resident 或一位 User 的 Mailbox | 对 `resident_id` 有 @viewer；对 `user_id` 有 @admin |
| `WatchMailbox` | 否（流式） | 从返回游标继续等待 User Mailbox 变化 | 对 `user_id` 有 @admin |
| `ClearMailbox` | 是 | 清空一个 Mailbox：Resident 的全部等待消息，或 User 的 Mailbox 条目与未读状态 | 对 `resident_id` 有 @contributor；对 `user_id` 有 @admin |
| `SetMailboxItemHeld` | 是 | 暂存或恢复一条尚未接单的 Resident 等待消息，保留相对顺序 | 对 `resident_id` 有 @contributor |
| `MoveMailboxItems` | 是 | 调整 Resident 等待消息的顺序，包括移到队首 | 对 `resident_id` 有 @contributor |
| `MergeMailboxItems` | 是 | 把若干条等待消息合并为一条 Mailbox 群体消息 | 对 `resident_id` 有 @contributor |
| `SplitMailboxItem` | 是 | 把尚未执行的群体消息拆回原来的消息 | 对 `resident_id` 有 @contributor |
| `RequeueMessage` | 是 | 把停止或失败的一轮放回队列：原请求以原消息 ID、发送者、时间和正文回到队首，随它送达的 info 重新等待，随下一条请求送达。接受最近几轮中停止或失败的请求，以及已接收但丢失执行位置的 queued 请求；后者必须保有同一 Resident 的完整原消息和接收封装。群体按原成员和顺序恢复，缺原件、前像冲突或成员已有其他执行位置时拒绝。原请求已在等待或正在处理时不重复入队；不从 prompt 或发送方副本重建原件。这是显式恢复，User 与 Resident 按相同的整理权限执行，不受后台自动恢复次数限制，也不消耗该次数。 | 对 `resident_id` 有 @contributor |
| `InjectMailboxItem` | 是 | 把一条等待消息立即交给当前正在进行的工作 | 对 `resident_id` 有 @contributor |
| `CreateNotification` | 是 | 向人类参与者发送通知，写入其 Mailbox 的“通知”栏 | 对“共享”有 @message |
| `UpdateMailboxItem` | 是 | 更新调用者自己的 Mailbox 标记，省略的标记保持原值。通知只能修改已读状态；聊天室 @ 提及仍提醒。 | 免检 |

## 读取

### `GetMailbox`

**读取一个 Mailbox；`resident_id` 与 `user_id` 二选一。**

带 `resident_id`：读取节点对话框 Mailbox 栏显示的内容，即等待中的项、正在处理的一轮和最近结束的几轮。

- `pending`：等待中的项。先是队列中的请求和群体，按处理顺序；再是等待中的 info，按到达顺序。每项有 `kind`（`request`、`group` 或 `info`）、`message_id`、发送者 `author_id`、来源 `origin`、时间 `created_at`、前 200 字的摘要 `preview`，带图片或文件时有 `attachments`（数量）；群体另有 `members`（各成员的消息 ID、发送者、时间和摘要）。
- `active`：正在处理的一轮，有请求的摘要和随它送达的 info（`infos`）；没有正在处理的一轮时为空。
- `recent`：最近结束的几轮（最多 10 轮），新的在前。每轮有请求的摘要、随行的 info、结果 `state`（`completed`、`cancelled` 或 `failed`）、结束时间 `finished_at`、失败时的 `error`，以及 `can_requeue`（这一轮能否用 `RequeueMessage` 放回）。
- `can_organize`：调用者能否整理这个 Mailbox（合并、拆分、调序、撤回、放回队列）。
- `revision`：当前等待顺序的标识，有请求到达、离开或调序时改变，与整理指令返回的 `revision` 相同。
- 正在执行的消息在 `active` 中，不在 `pending` 中；Resident 状态中的当前消息 ID 指向它。完整正文用 `GetMessage` 按需读取。默认方案要求对这个 Resident 有 viewer。

带 `user_id`：读取这位 User 的 Mailbox（对话、通知和待本人回答的问题），`related_resident_id`（可选）只读取与这个 Resident 相关的条目。带 `resident_id` 时不接受 `related_resident_id`。

- 结果：条目列表 `items` 和未读总数 `unread_count`。每项包含条目键、条目种类（对话或通知）、标题、摘要、来源、更新时间、运行或失败状态、是否未读和条目版本 `version`。置顶在前，其余按最近活动从新到旧，同一时间按 `key` 升序。
- `pending_requests`：当前仍待这位 User 回答且能在原对话回答的问题，与 `items`、未读和清除状态独立。返回全部符合条件的问题，不按最近消息条数截断；读取、展示或收起提醒不算回答。每项包含不透明的稳定 `key`、`source_resident_id/source_message_id`（源问题身份）、`resident_id/message_id`（可打开并回答的对话与消息）、`kind`（`question`、`approval` 或 `question_set`）、`created_at`、可选 `title` 和相对 `url`。Family 门面展示保留源问题身份，链接打开有权限的门面对话并定位问题；不返回问题正文或答案。`related_resident_id` 同时匹配源 Resident 和展示 Resident。回答、关闭、原生请求过期后不再返回；权限不足的用户也不返回。读取失败报错，不能用空列表代替失败。通知渠道按此快照判断待答状态，不能用对话已读推断问题已处理。
- `items` 与 `pending_requests` 都在服务端读取完整后返回，调用方无需额外分页。
- Resident 对话条目还给出 `latest_message_id`：这段对话最近一条可通知消息（Resident 的回复或发给这位用户的消息）的 ID，只在它是 `msg_` 消息 ID 时出现；`input_message_id` 是它回应的那条输入。两者取自 `version` 中的同名字段，调用者不必解析 `version`。聊天室条目不带这两个字段，消息用 `ListChatroomMessages` 读取。读原文用 `GetMessage(resident_id, message_id=latest_message_id)`。没有 `input_message_id` 时，这是对方主动发来的消息，按 `recipients` 判断是否发给自己；有 `input_message_id` 时，这是对请求的回复，普通回复不一定带 `recipients`，改用 `GetConversation(resident_id, input_message_id)` 确认那条输入由自己发出、回复在它的 `reply_message_ids` 中。`origin.sender` 说明由谁发出。读取不改变已读状态；标记已读用 `UpdateMailboxItem` 并以 `version` 作为期望版本。

### `WatchMailbox`

**等待与页面相同的 User Mailbox 变化；使用返回的 `cursor` 续读。**

- 参数：`user_id`（必填，Mailbox 所属 User 的用户名；等待自己的 Mailbox 时写自己的用户名）、`after_cursor`（可选，上次返回的续读游标；首次省略，先返回重读检查点）、`timeout_seconds`（可选，本次订阅时长，1–60 秒，默认 30 秒）。
- 结果：变化的条目键 `keys`（待回答问题沿所属对话变化提示，消费者据此重读完整 `pending_requests`）、续读游标 `cursor`，以及是否需要用 `GetMailbox` 重读的 `snapshot_required`。
- 订阅复用页面经权限过滤的变化数据，不轮询列表；无法定位到条目键的整表变化、Web 进程重启或游标已退出缓存窗口时返回 `snapshot_required`。

## User Mailbox 的已读、置顶与清理

### `UpdateMailboxItem`

参数为条目 `key`，以及 `muted`、`pinned`、`unread` 中至少一个布尔标记。省略的标记沿用当前值，条目仅属于实际调用者。结果为更新后的 `item`。通知只支持已读标记；对话置顶最多 50 个。静音保留实际未读，普通未读不计入提醒，聊天室 @ 仍提醒。

`unread=false` 将读点推进到当前提醒，`unread=true` 重新标为未读。调用信封的 `expected_version` 可指定实际看到的条目版本，冲突时返回 `instruction.version_conflict`。打开对话时可以使用 `key=resident:<Resident ID>`、`unread=false` 读到当前已索引提醒。

### `ClearMailbox`

**清空一个 Mailbox，整次清理是一个原子操作**（weihao 10-18）。`resident_id` 与 `user_id` 必须且只能给一个：

- **带 `resident_id`：取消这个 Resident 全部可以撤回的等待消息。** 由 SocietyService 在一个事务里执行，需要对该 Resident 有 contributor。不接受 `mode` 和 `section`。结果中 `cancelled` 为被取消数量，并返回 `resident_id`、`cursor`、完整 Resident `state`、`controls` 和当前 `queue`。已经开始执行或正在确认投递的消息不受影响，接单开关也保持不变。
- **带 `user_id`：清理这个 User 的 Mailbox。** 由 Portal Web 执行，需要对该 User 账号有 admin。`mode` 必填：`unread` 把未读条目标为已读，`all` 从 Mailbox 移除未置顶的条目；`section`（`conversation` 或 `notification`）限定清理的栏，省略时作用于两栏，不影响 Todo。结果是清理结果 `status`、实际处理的条目数 `cleared` 和 `items`。清理针对条目当前的活动；之后出现新活动的条目会重新出现在 Mailbox 中。

## 整理 Resident 的等待消息

以下指令都指向 Resident Mailbox 中的具体消息。默认方案要求对目标 Resident 有 contributor；领域不以 owner、发送者或同一 Lineage 成员关系另行放行。撤回一条等待消息用 `CancelInput`。

### `SetMailboxItemHeld`

**暂存或恢复一条尚未接单的等待消息。** 人类与 Agent 共用同一 Resident 队列时，整理者可以暂存阻塞后续请求的消息，或用调序让需要先处理的请求排到前面。

- 参数：`resident_id`、`message_id`、严格布尔值 `held`；`true` 暂存，`false` 恢复。权限与其他队列整理操作相同。
- 本操作作用于成员的等待队列；Family 门面尚未转交的路由请求不支持在门面暂存，按冲突拒绝。已转交请求的展示沿真实承接成员的等待状态传播，不另存门面暂存状态。
- 暂存项保留原消息 ID、作者、时间、正文、附件、引用与来源，仍显示在等待列表。接单跳过暂存项，选择顺序中的下一条可执行请求；全部暂存时不开始新的工作。服务重启、新消息到达和后台恢复不解除暂存。
- 恢复改变同一消息的暂存状态，不重新发送、不取消后重建，也不自动置顶；需要提前时另用 `MoveMailboxItems`。已接单或正在执行的消息不能暂存，不抢占当前工作。
- 暂存状态不同的项不能合并；同为暂存的项合并后仍暂存，拆分继承原暂存状态。暂存项不能立即注入，须先恢复；撤回与清空仍可取消暂存项。
- `GetMailbox.pending[].held` 和聊天等待项的 `held` 表示该状态。界面提供暂存、恢复、移到队首；调序只改变等待顺序，不自动按人类或 Agent 的身份重排。

### `MoveMailboxItems`

**调整等待消息的顺序（decision_15f7df737ed5 的“调序”）。**

- 参数：`resident_id`；相对移动用 `message_id` 加 `before_message_id` 或 `after_message_id` 中的一个，完整排列用 `order`（当前全部等待消息 ID）。移到队首就是移到当前第一条等待消息之前。
- 结果：调整后的队列、`revision`，以及 `reordered`（顺序是否变化）。
- 只改变等待顺序，不改创建时间、作者和内容；正在执行的消息不参与调序。等待输入仅有消息 ID，调序不操作 Execution 调度器。接单时才分配 Execution ID。
- 不带版本前提。`order` 有重复、遗漏或多出的 ID 时拒绝。要移动的消息或参照消息已不在队列中时，按冲突失败。

### `MergeMailboxItems`

**把若干条等待消息合并为一条 Mailbox 群体消息（decision_15f7df737ed5 的“合并”）。**

- 参数：`resident_id`、`message_ids`（选中的顶层等待消息，至少两条）。
- 结果：`group_message_id`、按处理顺序排列的 `member_message_ids`、调整后的队列与 `revision`。
- 展开后至少包含两条原始消息，成员条数不设固定上限；直接选择多条消息或展开已有群体遵循同一规则。
- 群体消息的作者是 Mailbox（来源 `tfi.message-origin.v2`，`initiated_by` 记录合并者），只有一个 `mailbox` 内容分段，按顺序引用成员。成员消息的原文、作者和时间都不变。
- 群体放在被选中项中最早一项的位置，其他项相对顺序不变；成员按它们在队列中的先后排列。选中已有群体时按成员展开，结果仍是一层，原群体以 `cancelled`（`mailbox_split`）结束。
- 群体作为一次输入执行，交给模型时逐条写出每个成员的作者、时间和原文。群体与其成员在同一事务中结算，成员得到同样的终态和回复；取消群体也取消全部成员。读取成员的输入状态时带 `grouped_into_message_id`，并跟随群体的进展。
- 不同发送者的消息可以合并：能把消息投递给这个 Resident 的发送者本来就被允许这样做。群体输入写明每个成员的发送者，并提示收到的 Resident 按发送者分别判断每条请求是否执行、能做到什么程度。执行群体时，Resident 调用指令只按它自己的权限判定；发送者与合并者只出现在回合的授权说明中，不参与判定（decision_b820faf42218）。
- 执行方式已经确定或独立的输入不能合并，按冲突拒绝：已被执行领取的项、注入当前轮的输入、`/compact` 等控制类输入，以及带独立上下文范围的输入。

### `SplitMailboxItem`

**把尚未执行的群体消息拆回原来的消息。**

- 参数：`resident_id`、`message_id`（群体消息）。
- 结果：`group_message_id`、`member_message_ids`、调整后的队列与 `revision`。
- 成员按顺序回到群体所在的位置；消息 ID、作者、时间和内容都不变，不重新发送。群体以 `cancelled` 结束，错误代码 `mailbox_split`。
- 群体已开始执行或不在等待队列中时按冲突失败。

### `RequeueMessage`

**把停止或失败的一轮放回队列；也可凭完整接收记录恢复丢失执行位置的排队输入（decision_15f7df737ed5 的“放回队列”）。**

- 参数：`resident_id`、`message_id`（这一轮的请求或群体消息）。
- 结果：`message_ids`（放回的消息：请求在前，随它送达的 info 按原顺序在后）、调整后的队列 `items` 与 `revision`。
- 放回的是原来的消息本身：请求以原消息 ID、发送者、时间和正文回到队首，Resident 空闲时直接成为下一项工作；它的输入状态回到 `queued`，群体连同成员一起回到 `queued`。随它送达的 info 回到等待列表的最前面，仍是原发送者，随下一条请求送达。那一轮的停止或失败提示留在对话中。排队输入没有执行位置时，仅在下述完整接收记录条件满足后恢复；缺少原记录时拒绝，不从提示词、发件副本或调用方正文重建消息。
- 同一请求已经占有目标 Resident 的顶层活动或等待位置时，调用保持该位置并返回成功，不新增队列项，也不重开随行 info；群体成员或其他附属位置不能作为顶层请求恢复。尚无执行位置的普通轮次重试，只接受最近 10 轮中有完整检查点并以 `cancelled` 或 `failed` 结束的一轮，包括首次预留后、尚未提交执行就停止的轮次；已完成、无检查点、窗口外及其他仍在运行的输入按冲突拒绝。图片附件的暂存副本和原图均不可取得时拒绝。重试按幂等键返回第一次的结果。
- 恢复已接收但丢失执行位置的输入，是另一种明确受控的情况：输入必须仍为 `queued`，没有活动或等待中的执行位置，且同一 Resident 的持久接收项及准备记录或本地检查点能证明原请求、群体成员和随行 info 的完整原文与身份。参数仍只有 `resident_id`、`message_id`，默认权限不变。记录缺失、冲突、跨 Resident、群体成员另属其他工作、输入已完成或取消时拒绝，失败不留下部分恢复。
- 恢复沿原输入 owner 加锁及事务提交：保留消息 ID、作者、时间、附件、引用、origin 和群体顺序，恢复必要的原消息并建立唯一队列位置，接单和额度门控照常生效。info 仍是 info，不单独激活。相同有效待执行位置再次恢复保持不变；原停止和错误历史不删除。
- 随行 info 必须有同一 Resident 的完整原消息及原轮次附带关系。正常随原失败或停止轮次消费的 info 可随原请求恢复；info 被独立撤回、原文缺失、身份或归属冲突时，整项恢复拒绝且不留下部分写入。
- 门面的失败输入：`resident_id` 为门面时，状态为 `failed` 的原请求放回 `queued`，重新发出门面收到消息的 Event，转交流程重新运行。门面输入没有执行轮次和检查点，不受最近 10 轮窗口限制；保持原消息 ID、作者、时间、正文和附件，失败回执留在 Conversation 事件中。已取消的请求拒绝，已有承接者的请求保持现状并返回成功，已排队、运行或完成的请求只返回现状。
- User 与 Resident 调用均属于显式恢复，不受后台自动恢复次数限制，也不消耗或重置后台计数；无需人类 owner 再次操作。后台扫描与后台发起的 Session 迁移恢复仍受自动恢复上限约束。调用者身份不能代替操作来源分类。

### `InjectMailboxItem`

**把一条等待消息立即交给 Resident 当前正在进行的工作。**

- 参数：`resident_id`、`message_id`。
- 结果：投递回执。`delivered` 表示当前工作已接收，`pending` 表示正在等待当前工作接收，`next_turn` 表示保留原消息交给下一轮。
- 当前工作确认接收后，这条消息才加入对话并移出队列。当前工作在接收前结束时，这条消息保持原 ID，优先交给下一轮执行，不会重复投递。
- 同一条消息已经投递后再次请求，返回原来的投递回执。
- 能否立即注入由当前执行后端的活动轮输入能力决定。支持时送入当前轮；当前轮未接收或已经结束时保留原消息交给下一轮，具体投递状态以回执为准。

## 个人 Todo

Todo 是可修改的个人清单。它与对话、通知及接单队列独立，写入不会启动 Resident 工作。

个人待办是由用户拥有的 `mailbox_todo` 资源，统一 ID 为 `mailbox_todo_<12位小写十六进制>`。通过 `RegisterResource` 登记，`fields` 包含接收者的 `user_id`、`text` 和可选 `date`；创建者取自认证调用者。用 `SearchResources(resource_type=mailbox_todo, user_id=用户)` 查询清单，用 `ReadResource` 读正文；`UpdateResource` 的 `changes.expected_version` 必须使用读取时的正整数版本，可修改 `text`、`date`、`completed`、`indent`。删除用 `UnregisterResource`。所有操作均按当前调用者和用户归属重新授权。

文字去除首尾空白后为 1–100 个 Unicode 字符；日期为 `YYYY-MM-DD`，新建默认香港时区当天。`indent` 是 0–4 的视觉缩进。服务保存完成状态、个人顺序及创建和更新时间。

已存在的 Todo 在保存前后均未完成，且 `text` 去除首尾空白后确有变化时，同一次 `UpdateResource` 把它移至香港时区当天的首位。显式传入 `date` 时使用指定日期并排在该日期首位。自动移动只修改该 Todo，其他条目的日期、位置和版本保持原值。

调序也用 `UpdateResource` 和读取到的版本。只传 `order`，在其中指定 `direction`（`up` 或 `down`）、`before_id` 或 `after_id` 之一。锚点必须属于同一用户，跨日期组时源项同步到锚点日期。用户只管理自己的清单；Resident 对用户待办的新增、读取与修改分别核验，删除和调序只允许拥有者。写入与顺序更新按用户串行，版本冲突防止覆盖并发更新。

Todo owner 在表不存在时于同一事务内创建完整业务列和排序索引。已有表的冷启动只解析业务列，缺列直接报错；备份持有共享读锁期间可以启动读取。正常读写仅使用规范 Todo ID，同一用户同一天按 position、todo_id 排序。历史 ID 转换和存量排序迁移属于停写维护，转换前检查冲突，失败时整笔回滚。

`mailbox_todo` 的通用资源入口采用其真实用户作用域：新增由认证 User 向本人或 Resident 向已配置且活跃的 User 投递，不因此授予发送者读取或修改权。读取、查找与普通修改对 Resident 要求目标 User 的 `@admin`；User 仅能操作本人清单；删除与调序只允许该 User 本人。已有项的目标 User 从 Todo owner 保存记录批量读取，调用方不能在参数或 changes 中覆盖。版本 CAS 与提交锁内的领域授权继续执行。

这个类型的正向权限要求替代通用资源项 contributor 检查；当前方案对原指令、目标 User、原资源范围的有效显式 deny 仍拒绝请求，包括不存在对应通用 permit 时的 deny。Todo 项上的凭证不能代替目标 User 的授权。每次请求和幂等重放重新检查当前权限，撤权后不返回旧成功回执。其他资源类型维持原需求解析与判定。

精确读、批量过滤、计数和 permission question 使用同一作用域规则。归属 reader 仅返回 ID→User，不返回正文；只读限定本批 ID，不迁移数据、不做 DDL，不在请求之间缓存归属或权限。批量查询在分页和计数之前过滤，无用户作用域的 Todo 查询仍拒绝。

## 通知人类

### `CreateNotification`

**向人类参与者发送一条持久通知，写入每位接收者的 Mailbox。**

- 参数：`title`、`message`、`recipients`（接收者用户名列表；省略时通知人类发起人，或 Resident 发起人的登记 owner）、`lineage_id`（可选，通知所属的 Lineage）、`severity`（可选，`info`、`success`、`warning` 或 `error`，默认 `info`）、`notification_id`（可选，调用者提供的稳定 ID）。
- 结果：通知 ID、接收者列表，以及本次是否新建（相同通知 ID 重复提交时为 `false`）。
- 接收者用 `GetMailbox` 读取通知，用 `UpdateMailboxItem` 与 `ClearMailbox` 标记和清理。由 SocietyService 执行。

## 参数名契约

下表列出 arguments 内的顶层参数名；必填条件、类型和枚举以 GetInstructionSchema 为准。调用信封中的 expected_version、idempotency_key 与 wait_seconds 不列入 arguments。

| 指令名 | arguments 参数名 |
| --- | --- |
| `GetMailbox` | `resident_id`、`user_id`、`related_resident_id` |
| `WatchMailbox` | `user_id`、`after_cursor`、`timeout_seconds` |
| `ClearMailbox` | `resident_id`、`user_id`、`mode`、`section` |
| `SetMailboxItemHeld` | `resident_id`、`message_id`、`held` |
| `MoveMailboxItems` | `resident_id`、`message_id`、`before_message_id`、`after_message_id`、`order` |
| `MergeMailboxItems` | `resident_id`、`message_ids` |
| `SplitMailboxItem` | `resident_id`、`message_id` |
| `RequeueMessage` | `resident_id`、`message_id` |
| `InjectMailboxItem` | `resident_id`、`message_id` |
| `CreateNotification` | `title`、`message`、`recipients`、`lineage_id`、`severity`、`notification_id` |
| `UpdateMailboxItem` | `key`、`muted`、`pinned`、`unread` |

格式名与版本须精确匹配当前规范值，校验规则见 decision_86aed2f0e8c7；本篇同时校验各字段和结构版本，不接受历史前缀或其他版本。


### 原输入恢复与 Trigger Path 终态

显式恢复失败或按既有合同可恢复的取消轮次时，沿原 ID、作者、时间、正文、成员及 info 恢复；预留新的 Execution 时同事务记录 input_retry 回执，绑定确切原执行与新执行。原 Trigger Path 保持原交付及终态事实，后续新执行属于原输入的独立重试，不追加到历史路径，不重开或清除历史终态。普通关联仍受终态禁止约束；只有恢复 owner 的完整、同 Resident/actor/原 primary/member 身份回执链才能识别独立重试。没有原 Execution 的合法 accepted orphan 沿现有接收恢复合同处理，不人为要求 Execution。接口参数、默认权限和取消恢复准入均不变；重复调用继续只保留一个执行位置。详见 decision_4adcc1ff2f2c 的运行恢复边界。

