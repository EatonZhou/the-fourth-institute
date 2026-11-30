---
kb_id: decision_d09c55133f12
type: decision
project: AI员工
created_at: '2026-11-10'
version:
  number: 3
  created_at: "2026-11-10"
  created_by:
    user: ""
    agent: "resident_a3dc51f3859d"
  updated_at: "2026-11-30T04:31:40Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 6
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/personal_phone_assistant.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/family/facade.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/telepus/test_personal_phone_assistant.py
  related:
  - decision_e1f177f05e4c
  - decision_66f5be947b67
  - decision_ae422b92c6f3
  - decision_9ad68dd077d4
  - decision_328fb2548b8f
  supersedes: []
  derived_from: []
metaness: 2
---

# Telepus 手机助手：手机渠道消息直连个人 Family 的专用成员

Telepus 把 Telegram 和微信上的消息交给用户的个人助手门面（decision_66f5be947b67、decision_e1f177f05e4c）。门面处理一条消息要先由 Router 判断、steward 分派，再由成员工作；在手机上，这一段等待明显偏长。手机助手是用户个人 Family 里的一个专用成员：来自手机渠道的消息由门面直接交给它，不经过 Router 和 steward；消息和回复仍显示在门面对话里，网页上看到的是同一段对话。

## 手机助手成员

- **何时加入。** 用户的第一条手机渠道消息到达个人助手门面时，如果他的个人 Family 里还没有手机助手，平台先把它加入，再投递这条消息。已经登记过 Telegram 或绑定过微信的用户因此不需要额外的升级步骤，每个用户只有一个手机助手，两个渠道共用。
- **执行设置。** 加入时复制该 Family 默认成员的执行设置（Backend、模型和推理强度）；之后由这个成员自己的设置决定，用户可以像其他成员一样修改。
- **职责。** 职责说明为手机场景编写：读者在手机聊天里，回复简短，不依赖本地路径、Portal 页面链接和宽表格；任务需要专门成员时，请 steward 分派，或告诉用户用 `/route <resident_id>` 直接联系那个成员。
- **生命周期。** 解除 Telegram 或微信绑定不移除手机助手，它的对话历史保留；用户再次绑定时继续使用同一个成员。删除用户时随个人 Family 一起删除。

## 手机消息的路由

消息带渠道来源（`origin.channel` 为 `weixin` 或 `telegram`，由平台写入，见 decision_ae422b92c6f3）并发给用户的个人助手门面时，门面按下面的顺序选择成员（其余路由规则见 decision_9ad68dd077d4）：

1. 回答某个问答卡片的消息，交给提问的成员。
2. 引用了某个成员回复的消息，交给写那条回复的成员。
3. 其他消息交给手机助手。

这三种情况都不经过 Router 和 steward。网页上发出的消息仍按原有规则由 Router 安排。Telepus 的精准路由（`/route`）直接投递给目标 Resident，不经过门面，不受影响。

网页上的 Solo 和静音设置只作用于网页消息：用户在网页上对成员 X 开了 Solo，手机消息仍交给手机助手。这种情况下，Solo 打开后的第一条手机消息之前，Telepus 在聊天里提示一次：“网页上你对 X 开了 Solo；手机消息仍由手机助手处理。想直接和 X 对话，发送 /route <X 的 ID>，/home 回到个人助手。”换了 Solo 成员时再提示一次。

## 显示

- 门面对话中，手机消息带“微信”或“Telegram”标记，回复的作者显示为手机助手，与其他成员的回复相同。
- 手机上，回复第一行是承接成员的名字：多数是“手机助手”，引用或问答时是原成员。
- `/where` 显示“个人助手 · 手机助手”；`/help` 说明手机消息由手机助手直接处理，以及引用和 `/route` 的用法。
- 等待提示（超过 5 分钟一次“仍在处理”）照常生效。

## 代价与边界

每个使用手机渠道的用户多一个 Resident。手机助手直接工作，执行成本与默认成员相同，高于 Router。复杂请求由手机助手判断是否交给专门成员，不再由 Router 挑人。

## 代码位置

- 成员选择：`management_portal/society_service/family/facade.py` 的 `direct_member` 按消息的渠道来源先于 Solo 和接续规则选择手机助手；Family 定义记录手机助手的成员 ID。
- 加入成员：个人 Family 的成员管理沿用 steward 加入成员的同一流程（decision_44cf587c1721、decision_328fb2548b8f）。
- Telepus：`/where`、`/help`、Solo 提示位于 `management_portal/telepus/`。

## 实现与本地命令

`personal_phone_assistant.ensure` 通过既有 `create_lineage_resident` 与 `join_new_resident` 创建、入组，沿用私人所有者边界。每个 Family 使用稳定的 `personal-phone-assistant:<family_id>` 创建键和数据库会话锁；生命周期回执记录成员身份，`family_storage.hydrate_programs` 把它投影为 Family 定义的 `phone_assistant_id`，不另设成员登记表。成员执行设置在首次创建时从默认 AMA 复制 Backend、模型、推理强度及对应 Backend 选项；后续不覆盖成员设置。

`family_facade.direct_member` 对可信 `origin.channel.kind` 为 weixin/telegram 的个人门面输入，优先返回问答或引用成员，其余返回手机助手。`family_chat_preferences` 的投递校验与对话过滤让手机请求及其回复不受网页 Solo/Mute 影响，普通转交仍核验成员归属、权限、取消与额度。正式直达链在到达事件之前转交，不调用 Router 模型。

私人 Family 每次 Solo 切换会通过既有 Lineage 共享状态保存通知代次，`GetFamilyChatPreferences.solo_notice_token` 返回该值；它只用于通知，Solo 真值仍在偏好表。Telepus 按聊天持久保存已提示代次，真正投递手机请求或提交问答时先返回提示；仅更改 Mute 不重复提示，退出再打开同一 Solo 会产生新提示。

`/help`、`/start`、`/where` 和 `/home` 用本地聊天状态生成目标说明，不查询 Portal。微信把帮助和目标合并为一次发送，保留分组，跳过本地命令的重复预刷新与 typing 请求；旧待发回复仍保持队列顺序。`weixin_adapter` 保留 `weixin_wait_ms`、`handle_ms`，增加 `dispatch_ms`、`send_ms`。网络发送和微信上游等待时间仍需实机观察。
