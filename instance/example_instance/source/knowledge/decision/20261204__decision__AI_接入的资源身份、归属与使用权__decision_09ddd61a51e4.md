---
kb_id: decision_09ddd61a51e4
type: decision
project: AI员工
created_at: '2026-12-04'
version:
  number: 12
  created_at: "2026-12-04"
  created_by:
    user: ""
    agent: "resident_1607e5997317"
  updated_at: "2026-12-05T09:25:48Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 7
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/docs/accounts/backend-registration.md
  - /opt/tfi/the-fourth-institute-dev/code/docs/accounts/execution-accounts.md
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/permission_system/scheme/builtin/default.json
  related:
  - decision_600ae27b0538
  - decision_b820faf42218
  - decision_7956d7cb4bde
  - decision_d40f59f5508f
  - decision_22227d0ad075
  - plan_6c942560b0b9
  supersedes: []
  derived_from: []
metaness: 3
---

# AI 接入的资源身份、归属与使用权

本 Design 规定 AI Backend 的账号怎样成为 Portal 的统一资源、归谁所有、谁可以使用，以及 Resident 怎样取得使用权。按额度调整使用范围的事件源（“由事件调整使用范围”一节的 `account.quota_below_threshold` 与 `account.quota_recovered`）尚未实现，是后续工作；`SetBackendUseScope` 已可由 Effect 调用。登记和页面流程见 [AI Backend 注册](/opt/tfi/the-fourth-institute-dev/code/docs/accounts/backend-registration.md)，指令分类见权限默认方案（decision_600ae27b0538）。

## 要解决的问题

每位 User 都应能接入自己的 AI Backend（订阅账号或模型 API），登记人拥有它的使用权和管理权，并能决定谁可以使用它：只有自己、指定的 User 或 Resident，或者全系统的所有人。执行账号现在是 ExecutionService 的配置对象，只有 `account_id`，没有资源身份和所有者，权限系统无法对单个账号授权。

## 核心对象：AI 接入

**AI 接入**是一种新的资源类型，类型键 `aibackend`，ID 形如 `aibackend_<12位十六进制码>`。一个 AI 接入对应一个凭据和计费身份：

- 一个订阅登录账号（`subscription_login`）是一个 AI 接入。
- 一个模型 API 条目，连同保存它时自动补齐的全部执行路线（直连和各 Harness 的 `api_profile` 账号），合为一个 AI 接入。这些路线共用同一份密钥和余额，分开授权没有意义。
- Provider 已有服务身份的账号（`service`）各为一个 AI 接入。

AI 接入只承担身份和授权。`account_id`、路线、容量键、调度设置、额度观察、登录状态和用量账本继续归 ExecutionService 所有，含义不变。AI 接入记录保存它包含的 `account_id` 列表和可选的 `api_id`；每个执行账号和模型 API 条目恰好属于一个 AI 接入，由 ExecutionService 在登记事务内维护这层对应。

## 管理者与在权限树中的位置

AI 接入只有一种，不区分个人的和站点的。每个接入有两项各自独立的设置：管理者（谁能登录、换密钥、改配置、删除和修改使用范围）和使用范围（谁能用它）。两者都由权限表项表达。

全部 AI 接入放在 R 树（资源树）“共享”下的分类节点“AI 接入”（`@ai_backends`）下，所以一条写在这个节点上的表项覆盖全部接入。管理者来自两处：

- **登记人**：默认方案新增关系规则“AI 接入登记人”，对每个 AI 接入写一行 (登记人, `@admin`, 该接入)，与现有的“Workspace 登记人”规则同构。登记人是登记它的认证调用者；Resident 处理某位 User 的输入时代为登记的，这位 User 同为登记人（`created_for`）；个人 AMA 的 Resident 登记时连同其主人。
- **Portal 管理员**：管理员节点对“共享”的现有表项覆盖全部 AI 接入，管理员因此可以接管登录失效、登记人已离开或无人维护的接入。

登记人可以把管理权交给其他主体，做法是写一条 `@admin` 表项。本 Design 实现时已存在的执行账号和模型 API 没有记录登记它的 User（登记记录里只有执行登记的 Resident 或维护脚本），它们各补登记一个资源身份，由 Portal 管理员管理，使用范围设为“所有人”。补登记只增加身份和权限表项，账号本身、它的登录、额度、调度设置以及已绑定它的 Resident 和会话都不变，可用结果与之前相同。一个由某位 User 登记、使用范围设为“所有人”的接入，与这些已有账号的接入是同一种对象，只是管理者不同。

“全员可读”规则覆盖“共享”，所以任何主体都能解析到一个 AI 接入并读到它的公开投影。使用范围限制的是能否使用，不隐藏接入的存在。

## 使用权：A 树节点“使用 AI 接入”

A 树（动作树）在“协作”（`@contributor`）下新增分类节点“使用 AI 接入”（`@use_backend`），与“使用设备”同级。对一个 AI 接入持有它，表示可以让模型调用落到这个接入上。`@admin` 和 `@contributor` 包含它，所以管理者始终可以使用自己管理的接入。

## 使用范围：一组授权对象

一个 AI 接入的**使用范围**是一组授权对象，保存在这个接入自己的记录里。授权对象可以是：

| 授权对象 | 覆盖的主体 |
| --- | --- |
| 所有人 | 全部 User 和全部 Resident |
| 某位 User | 这位 User 及其个人 AMA |
| 某个 Project、Lineage 或 Resident | 该 Project 或 Lineage 的全部 Resident，或单个 Resident |

权限系统把使用范围当作接入的一种关系读取：默认方案的关系规则“AI 接入的使用范围”为范围中的每个对象生成一条表项 (该对象, `@use_backend`, 该 AI 接入)，“所有人”对应 P 树（主体树）的根。范围改变时，旧范围的表项换成新范围的表项。范围保存在接入记录里而不只是权限表里，所以切换权限方案、重新生成权限实例后它仍然成立。

常说的“公用”和“私有”是这组对象的两个取值：公用是只含“所有人”，私有是空（只剩管理者自己）。它们不是独立的开关或枚举字段，其他取值例如“一位 User 加 AI员工 项目的 Resident”与它们是同一种东西。最常见的用法是把几个接入设为公用，供全系统的 User 和 Resident 使用。

新登记的接入默认私有，登记时可以直接给出使用范围，例如登记时就设为公用。默认方案不为“AI 接入”节点写全员放行的节点规则：公用一律来自接入自己的使用范围，所以任何接入从公用改为其他范围都是同一种操作。

修改使用范围使用指令 `SetBackendUseScope`，参数是 AI 接入的 ID 和完整的授权对象列表，一次把使用范围替换成这个列表。它是幂等的：范围已经等于目标时不产生变化。页面的“使用范围”面板提供“所有人”“仅自己”两个快捷选项和自定义对象选择，都调用这条指令；自动化也使用它。它要求对该 AI 接入有 `@admin`；使用范围内的主体不持有 `@admin`，不能把接入再授给其他 User 或 Resident。

使用范围之外的授权照常使用权限表项：给某一类 User（例如全部一般用户）授权，或用 deny 表项把个别主体排除在外。这些表项不属于使用范围，修改使用范围不改动它们。

## 指令的权限要求

| 操作 | 判定 |
| --- | --- |
| 登记 AI 接入（订阅账号或模型 API） | 免检，任何 User 和 Resident 都可以登记；登记后按“AI 接入登记人”规则管理，与 CreateProject 的做法相同 |
| 登记时使用主机资源：已有的账号目录、Provider 已有的服务身份、主机上的密钥文件路径、本机回环地址 | 通过主机目录浏览指令的判定（默认方案中对“共享”有 `@admin`） |
| 为已有的模型 API 增加执行路线 | 对该模型 API 所属的 AI 接入有 `@admin` |
| 登录、取消登录、读写原生配置、修改登记、更换密钥、修改调度设置和 credits 允许、删除 | 对该 AI 接入有 `@admin` |
| 修改使用范围（`SetBackendUseScope`） | 对该 AI 接入有 `@admin` |
| 列出账号和模型 API、读取接入检查状态、发起连接测试、读取用量事件 | 对该 AI 接入有 `@use_backend`；列表只返回调用者能使用或管理的项，并逐项给出调用者能否使用、能否管理 |
| `CompleteChat` | 所用模型 API 所属的 AI 接入对调用者满足 `@use_backend` |

登记对所有人开放，但不带来触碰主机的能力：非管理员登记的订阅账号一律放在系统生成的目录里。主机上已有的目录可能保存着别人的登录，服务身份属于站点，密钥文件路径会让服务端读取主机文件，回环地址能到达主机上的中转服务，所以这四项单独判定。

只有 `@use_backend` 的主体看到的是公开投影：名称、Provider、种类、模型目录、登录状态和额度读数。账号目录、密钥文件路径、登录验证码和原生配置只对持有 `@admin` 的主体返回。

## 由事件调整使用范围

使用范围可以由 Lineage 的 Event 和 Effect 自动调整，例如某个公用账号的剩余额度低于阈值时收回为私有，把余下的额度留给管理者。这由两部分组成：

- **事件源 `account.quota_below_threshold`**：配置一个执行账号、一个额度指标（订阅窗口的剩余百分比或计费余额）和阈值。ExecutionService 的账号观察得到完整、新鲜且严格低于阈值的读数时触发一次；读数回到阈值或以上之后才能再次触发。读数过期、缺失或读取失败不触发。对应的 `account.quota_recovered` 在读数从低于阈值回到阈值或以上时触发，用于恢复原范围。配置事件源要求对该账号所属的 AI 接入有 `@use_backend`，因为它会持续读出这个接入的额度状态。
- **Effect 调用 `SetBackendUseScope`**：目标范围写在 Effect 的配置里，可以是任意授权对象列表，不限于公用和私有。Effect 的执行身份按 decision_ae422b92c6f3 确定，这个身份须对该 AI 接入有 `@admin`；个人 AMA Lineage 中的 Effect 按其主人判定，主人是该接入的管理者时满足。

范围收窄后的效果与手工撤回相同，见下一节的“撤回”：进行中的一轮照常结束，之后失去使用权的 Resident 的输入以“没有使用权”结束，直到使用权恢复或为它改选账号。

这与账号的 Close 阈值是两种不同的保护。Close 阈值在额度低时关闭所有关联 Resident 的接单，包括管理者自己的；收窄使用范围只让范围之外的主体停用，范围之内的主体继续使用。

## Resident 的使用权

Resident 是独立的被授权主体。一次执行能否落到某个 AI 接入，判定的是执行这次工作的 Resident，不是触发它的消息发送者；定时事件、Lineage 连线和 Resident 之间的消息因此按同一规则工作。

- **个人 AMA**：权限引擎把登记了所有者的 AMA Resident 按所有者判定（decision_b820faf42218 §5.5），所有者持有的使用权（自己管理的接入、使用范围包含他的接入）对其 AMA 自动生效。
- **项目中的 Resident**：使用范围包含它时可用。公用的接入对全部 Resident 可用；其他情况下由管理者把单个 Resident、它所在的 Lineage 或 Project 加入使用范围。
- **开始每轮工作前判定**：Society 在把一份输入交给执行层之前，确定这轮工作将落到的账号（新选出的账号、已建立会话绑定的账号，或设置中固定的账号），并判定该 Resident 对它所属的 AI 接入有没有使用权。没有时这份输入不派发，以“没有使用权”结束，错误信息写明是哪个 AI 接入，并提示请管理者把它加入使用范围或为这个 Resident 改选账号。Family 的 Router 与 Steward 保留已受理的工作，等使用权恢复或账号改选后继续。
- **选择账号**：Resident 设置里的账号选择只列出该 Resident 能用的账号；新建 Resident 时列出创建者能用的账号。
- **自动选择与额度切换**：新会话的自动选择、额度耗尽后的切换候选先按 Resident 的使用权过滤，再应用原有的 Provider、种类、计费范围、模型和负载规则。使用范围不包含该 Resident 的接入不会被选中。
- **撤回**：使用范围收窄（手工或由事件触发）后，已经派发的一轮照常结束；之后的每轮工作按上面的判定处理。已经建立会话的 Resident 不自动换到其他账号，自动模式也是如此：自动选择只发生在建立新会话和额度切换时。
- **Fork**：子节点按自己的使用权判定。接入是公用的，或授权写在 Lineage 或 Project 节点上时，子节点自然满足；只授给父 Resident 本身时，子节点开始工作时得到同样的“没有使用权”结果。
- **没有 AI 接入的路线**：Provider 内置、未登记为执行账号的身份没有对应的 AI 接入，不做这项判定。

## 不变量与边界

- 一个执行账号或模型 API 条目恰好属于一个 AI 接入；删除 AI 接入沿用现有的空闲与引用保护，账号目录保留。
- 使用权只决定模型调用能否落到这个接入上，不授予读取凭据、修改配置或查看他人对话的能力。
- 权限判定作用于 Portal 的指令和执行路径。账号目录和密钥文件在同一台主机上，持有主机权限或能运行无沙箱脚本的主体不受本 Design 约束；需要与这些主体隔离的凭据不应接入这台主机。
- 被授权的 Resident 可以被任何人发消息，接入的额度因此可能被授权范围之外的人间接消耗。管理者通过现有的按 Resident 用量统计查看去向；按授权设置额度上限不在本 Design 内。
- 订阅账号是否允许多人共用由服务商条款决定，Portal 不判断，责任在登记人。
