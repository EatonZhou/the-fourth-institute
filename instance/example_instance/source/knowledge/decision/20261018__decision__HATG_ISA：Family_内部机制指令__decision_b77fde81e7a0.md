---
kb_id: decision_b77fde81e7a0
type: decision
project: AI员工
created_at: '2026-10-18'
version:
  number: 35
  created_at: "2026-10-18"
  created_by:
    user: ""
    agent: "resident_7765faecc45a"
  updated_at: "2026-12-01T09:06:23Z"
  updated_by:
    user: ""
    agent: "resident_f47a0dd1be92"
importance: 5
ai_generated: false
links:
  source: []
  related:
  - decision_89b9df038a95
  - decision_a64b3ea2c3c5
  - decision_44cf587c1721
  supersedes: []
  derived_from: []
---
# HATG ISA：门面与转交指令

Family 门面接收对外请求。从仍有效的 Family 名册中，以门面角色定位该 Family，直接业务成员与 Steward 构成门面的转交对象。转交保留原发送者、原消息内容和附件访问身份；门面保存原请求与实际承接者的关联，同一原请求同时只有一个承接者。

选谁承接、承接者关闭接单怎么办、没有合适对象怎么办、失败怎么跟进、什么时候汇总摘要，由 Family 路由和维护职责决定（thinking_ca8f397a47de）。Family 的运行图见 decision_89b9df038a95，运行维护见 decision_a64b3ea2c3c5，消息路由见 decision_9ad68dd077d4，工作摘要的存储与维护见 decision_d19b9909a674；所有指令共同遵守的调用格式、执行流程和错误语义见 decision_898b8911a2ff。创建、解除、删除和修改 Family 用 Family 类指令。

## 指令一览

| 指令 | 改变状态 | 作用 | 默认方案要求 |
| --- | --- | --- | --- |
| `RelayRequest` | 是 | 以原作者身份把门面原请求交给成员 | 对 `resident_id` 有 @contributor |
| `KeepFacadeNotice` | 是 | 在门面收下告知，保存为摘要来源 | 对 `resident_id` 有 @contributor |
| `ReassignRequest` | 是 | 将可改派的原请求交给新成员，保留原承接记录 | 对 `resident_id` 有 @contributor，领域另核验改派身份 |
| `ReplyToFacadeMessage` | 是 | 按指定外发消息把回复交给其原写作者 | 对 `resident_id` 有 @message |
| `CheckRelayTarget` | 否 | 判定一个转交对象现在能否承接：可承接或不可用 | 对 `resident_id` 有 @viewer，领域再次核验门面可读 |
| `GetRelayContext` | 否 | 按需读取转交所需的候选对象、原请求或冻结的上一轮 | 对 `resident_id` 有 @viewer，领域再次核验门面可读 |
| `RelayMessage` | 是 | 兼容已保存的转交、收下告知、改派及回复调用 | 普通转交、收下告知和改派对 `resident_id` 要求 @contributor，回复外发消息要求 @message |
| `ResolveRelayedRequest` | 是 | 将已经完成的复核成果归档到原失败请求，保留原失败回执且不重新执行 | 对 `resident_id` 有 @contributor |
| `GetFacadeSummaryStatus` | 否 | 读取门面汇总状态、材料与来源版本 | 对 `resident_id` 有 @viewer，领域另核验读取身份 |
| `GetFacadeSummaryInputs` | 否 | 已保存程序使用的兼容名称，与 GetFacadeSummaryStatus 共用读取入口 | 对 `resident_id` 有 @viewer，领域另核验读取身份 |

失败输入的重开使用 `RequeueMessage`，它同样作用于门面的失败输入，见下文“重开门面的失败输入”。读取原请求经转交链后的实际状态与回复使用 `GetInputState`。

## 门面的转交对象

`Familize` 建立 Family 和门面，`UpdateFamily` 修改成员。Society 从当前 Family 的角色关系读取转交对象；嵌套 Family 作为直接成员时，候选身份是内层门面。移出成员后，后续转交按新名册判定，已受理的请求保留其承接记录。名册维护和解散使用 Family 生命周期指令及相应 Lineage 权限，见 decision_44cf587c1721。

## 判定转交对象

### `CheckRelayTarget`

`CheckRelayTarget(resident_id, member_id)` 只读判定门面的一个转交对象现在能否承接新请求，返回 `status`：

- `ready`：已登记且可接单；普通成员 reason 为空，嵌套门面为 facade。
- `unavailable`：成员缺失或已删为 member_unavailable，重启或生命周期操作待办为 lifecycle_pending，接单关闭为 intake_closed。

返回 status 和 reason。此读取不改变状态，投递时仍核对当时的成员关系、权限及撤回情况。

`member_id` 不在当前转交对象中时，`CheckRelayTarget` 返回 `status=unavailable`、`reason=not_member`。实际转交会再次检查成员关系。

## 转交

### 转交原请求

`RelayRequest` 使用 `resident_id`、`message_id` 和 `member_id` 指定门面、原请求与承接成员，可用 `reason` 记录选择理由。原请求的内容、作者和附件访问身份随投递保留。成功回执含 `status=relayed`、`member_id` 与承接者的 `message_id`。调用者判定请求依赖同一发送者的上一轮时，可显式给出 `continue_previous=true`，平台附上受理时冻结的上一轮材料。

同一原请求的转交互斥。在途重复调用可返回可重试的 `instruction.in_progress`；已受理的重复调用返回原关联。撤回优先，已撤回时返回 `withdrawn`。普通转交中断后，同键重试在原执行的活动锁内核验冻结的目标和受理回执。

### 收下告知

`KeepFacadeNotice` 用门面和原请求 ID 收下结果报告或纯告知，可附 `reason`。门面记下告知，返回 `status=kept`，最近 20 条告知进入门面摘要来源。未转交的失败输入也可以收下，原失败状态和回执保留。已转交的请求不能再收为告知。

### 改派原请求

`ReassignRequest` 用门面、原请求和新成员的 ID 发起改派，可附 `reason`。领域核验调用者为原发送者、该门面的管理者或本 Family 的 Steward，并检查新成员及原承接者的状态。原承接者正在执行时须先停止该轮。改派保留旧承接者、来源和理由；同一原请求同时只有一个当前承接者。

### 回复门面发出的消息

`ReplyToFacadeMessage` 使用门面 `resident_id`、`reply_to_message_id` 和 `message`。原外发消息决定承接者，服务按当前身份校验消息与门面的关系，写入回复正文或附件并返回 `status=replied`。可用 `business_ref` 关联业务记录。

### 兼容调用

已保存的程序可继续使用 `RelayMessage`。指定原请求与成员执行普通转交，`notice=true` 收下告知，`reassign=true` 改派请求。`continue_previous` 仅用于普通转交。回复分支提供 `reply_to_message_id` 和 `message`，可附 `business_ref`，并与原请求转交参数互斥。默认方案对两种权限分支与对应专用指令要求相同的权限级别。改派撤回原成员排队副本时，平台核对发起本次改派的指令权限，并检查原消息、当前承接者和已登记的改派意图。

## 读取转交材料

### `GetRelayContext`

`GetRelayContext(resident_id, message_id, section?)` 是只读入口。`resident_id` 为门面，`message_id` 为已经存在的门面原请求；先按当前调用者核验可见性，再读取。

- `section=members`（默认）：返回门面当前名册中转交对象的 ID、角色、名称和可读状态，以及该请求原发送者的 Solo/Mute 约束，列表已经按这些约束过滤。已受理请求读取冻结约束；尚无快照时只读当前设置，不创建快照。嵌套团队以内层门面为候选；缺失或不可读的对象标为 `unavailable`。摘要、工作状态和能力不合并返回，使用各自指令按需读取。
- `section=request`：返回原请求的作者、正文、附件引用和被引用的消息，取自受理时冻结的材料。
- `section=previous_round`：返回受理原请求时已冻结的唯一上一轮问答，缺失为 null。读取不扫描会话、不替换候选、不建立续谈关系。
- 结果都包含 `resident_id` 与 `message_id`；`section` 不支持取全，读取入口不变成每轮自动整包预取。

## 归档复核成果

### `ResolveRelayedRequest`

参数：`resident_id`（门面）、`message_id`（原失败请求）、`review_message_id`（复核输入）、`reason`。结果为 `status=archived`、原 `message_id`、`review_message_id` 和真实 `reply_message_ids`。它不投递新业务、不重开失败输入；前提与来源校验见 decision_a64b3ea2c3c5。

## 汇总材料

### `GetFacadeSummaryStatus`

`GetFacadeSummaryStatus(resident_id, overview_only?)` 读取门面摘要的来源。兼容名称 `GetFacadeSummaryInputs` 使用相同的参数、权限、处理器和回执。调用者须能读门面，且为门面本人、本 Family 的 Steward，或拥有该门面管理权。门面与本 Family 的 Steward 按名册读取本 Family 的业务成员；其他获准调用者按其可见范围读取成员材料。默认返回 `title`、`goal`、`members`、`notices`（门面收下的最近告知，含正文，其指纹计入 `source_versions`）、`previous_summary`、`source_versions`、`needs_update`、`facade_needs_update`、`consolidation_due`。`consolidation_due` 只列到期业务成员的 `resident_id`、`revision`、`level`、`reason`，不带成员各层全文；承担团队运转角色的转交对象不进入归纳清单。内层门面不进入外层归纳待办。

`overview_only=true` 返回门面 ID、是否需要更新、归纳待办和 `notification`，并在有待办且确定当前 Steward 时返回 `notification_delivery`。概览省略成员全文、门面旧摘要及来源列表。`notification` 可直接交给 `DeliverMessage`。同一批材料始终复用同一消息 ID，跨小时也保持不变。`notification_delivery` 包含 `resident_id` 和 `status`。`unsubmitted` 表示暂无受理记录，`accepted` 表示当前 Steward 已受理该门面的同批摘要任务，`conflict` 表示身份或受理证据不匹配。`needs_update` 表示门面来源有变化或有到期待办，与该批任务是否已受理分别判断。来源版本考虑内容、缺失、标题、名单和目标。

## 重开门面的失败输入

门面管理者用 `RequeueMessage(resident_id=门面, message_id=原请求)` 重开尚无承接者的失败输入。服务保留消息 ID、作者、正文、附件和原失败回执，将输入重新排队并唤醒观察者。已经转交的请求返回现有承接状态，排队、运行或已完成的输入返回当前状态。已撤回的请求返回冲突。权限、幂等与显式恢复语义见 decision_c54e68a82d7a。

## Family 路由与维护职责

Router 根据原请求和候选成员选择转交或收下告知。Steward 可以读取已转交原请求的状态、改派、重开失败输入或归档复核成果。Society 按 Family 的持久职责和输入状态安排恢复、通知与回顾；维护摘要时使用 `GetFacadeSummaryStatus` 读取待办与来源版本，使用 `UpdateFacadeSummary` 提交汇总。具体触发条件和投递回执见 decision_a64b3ea2c3c5。

## 参数名契约

下表列出 arguments 内的顶层参数名；必填条件、类型和枚举以 GetInstructionSchema 为准。

| 指令名 | arguments 参数名 |
| --- | --- |
| `RelayRequest` | `resident_id`、`message_id`、`member_id`、`continue_previous`、`reason` |
| `KeepFacadeNotice` | `resident_id`、`message_id`、`reason` |
| `ReassignRequest` | `resident_id`、`message_id`、`member_id`、`reason` |
| `ReplyToFacadeMessage` | `resident_id`、`reply_to_message_id`、`message`、`business_ref` |
| `CheckRelayTarget` | `resident_id`、`member_id` |
| `GetRelayContext` | `resident_id`、`message_id`、`section` |
| `RelayMessage` | `resident_id`、`message_id`、`member_id`、`notice`、`continue_previous`、`reassign`、`reason`、`reply_to_message_id`、`message`、`business_ref` |
| `ResolveRelayedRequest` | `resident_id`、`message_id`、`review_message_id`、`reason` |
| `GetFacadeSummaryStatus` | `resident_id`、`overview_only` |
| `GetFacadeSummaryInputs` | `resident_id`、`overview_only` |
