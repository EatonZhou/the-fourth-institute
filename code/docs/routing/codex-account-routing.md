# Codex 账号路由、会话归属与故障切换

Portal 可登记多个 Codex 登录账号，每个账号有独立的账号目录和 Codex App Server 实例。Resident 开始一个新的 Codex 会话时，Portal 要决定用哪个账号；自动模式按兼容模型和可用额度选择账号；会话一旦在某个账号上建立，之后的每一轮都回到这个账号。

本 Design 说明 Codex 账号怎样登记、新会话怎样选择账号、何时沿会话迁移流程换账号，以及已有会话的归属和运行设置的校验。所有 Provider 共用的执行账号目录、额度保护和调度设置见 [执行账号规范](../accounts/execution-accounts.md)；账号登记见 [执行账号登记](../accounts/backend-registration.md)；会话迁移见 [会话切换](session-account-switch.md)。App Server 部署及 Codex 会话协议仍由 Portal 对应设计资源维护。

## 基本概念

- **执行账号**：ExecutionService 中一个可以承担执行的账号，用全局唯一的 `account_id` 标识（[ExecutionService 执行账号：目录、额度观察、接单阈值与调度设置](../accounts/execution-accounts.md)）。Codex 账号沿用登记中的账号 ID，例如 `codex_alpha`。
- **路由 ID（`backend_route_id`）**：Codex 内部区分账号的名字，对应账号登记的 `route_id`，例如 `alpha`。它保存在会话记录里，Codex 客户端据此连接对应账号的 App Server。
- **Codex 账号路由**：一个 Codex 登录账号在 Portal 中的配置，包括它的账号目录（`CODEX_HOME`）、App Server 的 Unix socket和初始并发上限。
- **容量分区**：调度器为每个账号单独计算并发和派发间隔的单位。Codex 账号的容量分区键是 `codex:<路由 ID>`，例如 `codex:alpha`。
- **会话归属**：Portal 会话记录中保存的 Provider、路由 ID 和原生会话（Codex 中称为 thread）ID。归属一旦建立，这个会话后续的每一轮都回到同一个账号。

## Codex 账号与执行账号

- **对外账号 ID 与路由 ID 由登记关联。** 例如 `codex_alpha` 对应路由 `alpha`，传入任一种名字都找到同一个账号；容量分区沿用 `codex:<路由 ID>`，已保存的并发和派发间隔跟着账号走。
- **每个请求在进入队列前确定账号。** Codex 请求按会话记录中的路由 ID，或按下文的新会话规则得到路由，再换算成执行账号；这个账号决定容量分区和用量归属。
- **已有会话只能用它自己的账号。** 会话已经绑定 thread 时，请求必须带着会话记录中的路由 ID。换账号要通过 `RestartSession` 迁移会话（decision_d19b9909a674）。
- **用量按实际执行的账号记录。** 统计口径取执行时真正使用的路由，而不是 Resident 当前设置中的账号，因此会话迁移后历史用量仍记在原账号上。统计规则见 [Execution usage 的增量记账与归因边界](../usage/token-usage.md)。

## Codex 账号路由

### 账号登记与路由投影

Codex 账号由 PostgreSQL 的 `execution_accounts.registrations` 保存，账号登记和管理入口见 [AI 执行账号登记与管理页：Provider、执行账号与模型 API](../accounts/backend-registration.md)。`CodexRoutes` 从登记派生路由；账号数量和初始容量都以当前登记为准，不再由仓库 YAML 定义。

| 字段 | 含义 |
| --- | --- |
| `account_id` | 执行账号的全局标识，也是服务实例和账号目录的标识 |
| `route_id` | Codex 客户端和已有会话使用的路由标识 |
| `enabled` | 是否接收新工作 |
| `max_concurrency` | 初始并发上限；运行中生效的容量由调度设置管理 |

账号目录记在账号登记的 `config.account_dir` 中，是规范绝对路径；放在哪里由主机用户决定（《Portal 实例协议》「执行账号目录」）。socket 由 `account_id` 推导，放在实例 `runtime/` 下的 `s/codex-<account_id>.sock`。

登记入口校验字段类型、标识格式及 Provider 内路由唯一性；未知账号或路由报错，不从主机目录补找。新会话使用统一账号选择规则（[AI 执行账号登记与管理页：Provider、执行账号与模型 API](../accounts/backend-registration.md)）。路由投影按短缓存重新读取登记，已有会话仍以保存的路由归属为准。

运行中的并发和派发间隔以 ExecutionService 的调度设置为准，可通过 Home 或 `UpdateProviderAccount` 修改（[ExecutionService 执行账号：目录、额度观察、接单阈值与调度设置](../accounts/execution-accounts.md)）。已有账号的 ID、容量分区键与会话归属在登记存储变更后保持连续。

### 待选账号与已有绑定

创建 Resident 时可以只登记身份。省略后端时，系统保存 Codex 作为后端占位，账号路线留空。身份登记完成、接单开启或保存模型设置都不能证明已选账号。没有原生绑定时，这种空值表示等待配置。额度观察和 Family 账号归属查询返回未分配，普通重启和固定模式缺少来源及目标时返回 `execution_account_required`。首次选账号可以指定目标账号，也可以在切换时显式提交 `account_selection=auto`。仅保存日常选号策略不会为待配置身份分配账号。

创建时指定 Codex 并留空账号，或在切换时请求自动选择，统一按所提交的模型和推理强度筛选候选。新会话的账号仍须符合登记、使用权及计费范围。已有原生绑定时，按绑定的路由核对当前登记。绑定缺少必需路线或指向未登记账号时，需独立诊断，普通重启不会代选其他账号。

### 设计点

- **先确定账号再准入。** 显式固定路线使用该账号；自动模式在同后端、同计费范围内依据兼容性、绑定、额度与负载选择路线。后续组件只使用确定下来的路由。
- **Fork 默认使用来源 Resident 当前的账号。** 调用 `ForkResident` 时没有指定 `account`，新 Resident 与来源使用同一个账号，并继承来源的全部运行设置；指定了 `account` 时才换账号：来源已经有会话时，新 Resident 不在新账号上续接来源的 thread，而是在新账号上新建会话，并以 Portal 种子方式把来源上下文复制过去（[Resident Fork 的上下文继承与 Provider 选择](../providers/resident-fork.md)）；运行设置按新账号的模型目录重新校准。Fork 界面只为 Codex 提供账号选择（账号适配层的 `resident_selection`），其他 Provider 的 Fork 默认沿用来源账号。
- **原生连接失败不另行选账号。** Backend 不再维护备用列表，不因 CodexAppServerUnavailable 或其他错误改写当前执行的容量归属。真实用量错误且开启故障切换时仅统一账号策略可提出候选，并由 RestartSession 保留上下文迁移。旧 allow_backend_route_fallback 参数不再触发独立回退。
- **已经开始的会话不再换账号。** 会话已经绑定 thread，或者本轮输入已经被 App Server 接受后，任何错误都不会让它换到另一个账号重发，避免产生重复的 thread、重复的输入和分叉的历史。

```text
请求 → 已有会话绑定 / 固定账号 / 统一自动选择
     → 选定账号容量分区 → 原生 thread → 保存实际归属
真实用量失败且允许切换 → 统一兼容候选 → RestartSession(preserve) → 核实原输入
```

### 已有会话的归属

会话记录（由 SessionManager 保存，[SessionManager 与 Provider Binding](../providers/session-binding.md)）是会话归属的唯一依据。普通的下一轮和不换账号的 Fork 都使用记录中的路由；App Server 客户端的缓存、当前工作目录或账号目录扫描都不能改变它。

读取原生 rollout 时，调用方必须提供会话已绑定的账号和合法 UUID 格式的 thread ID。查找只在该账号的 `sessions` 与 `archived_sessions` 内进行，不跨账号推断归属。

原生 Codex 索引的 `threads.rollout_path` 以账号目录为基准保存相对路径。账号目录取自账号登记，服务以该目录作为启动 cwd；Resident 工作目录不参与索引定位。原生写入的绝对路径由统一 SQLite 写入规则转为相对路径，账号目录移动后只需更新登记。已有绝对索引的核验、备份、迁移与服务启动约束见 [Provider 运行时的安装、依赖更新与 Codex App Server 部署](../providers/runtime-installation.md)。

### 运行设置的完整组合

Codex 的运行设置以“账号、模型、推理强度（Effort）、速度（service tier）”四项为一个整体校验。可选的模型、每个模型支持的推理强度和速度，都来自目标账号 App Server 的 `model/list` 结果；这份目录按账号缓存 60 秒，标记为隐藏的模型不列出。

- **显式修改时整体校验。** 创建 Resident、修改运行设置或切换账号时，四项组合必须在目标账号的目录中可用；不可用时整个操作失败，不写入其中一部分。
- **原账号目录校准。** 执行前，Portal 用当前目录重新检查 Resident 保存的组合；目录已经变化、组合不再可用时，自动换成目标账号的默认模型、该模型的默认推理强度和标准速度，并保存下来，这属于原账号的模型目录校准。自动换账号必须匹配已确定的模型和推理强度，不能借账号选择隐式更换模型。
- **速度字段总是可见。** 目录没有提供速度选项时，页面仍显示速度字段并标为不可用，保存值和实际请求都使用标准速度。

## 新增 Codex 账号

管理员在 AI Backend 管理页创建 `provider=codex`、`kind=subscription_login` 的账号，或调用 `RegisterProviderAccount`，设置账号标识、路由、初始容量。登记时给出账号目录，目录不存在时由登记入口创建；已启用账号通过服务控制面准备对应的模板实例。

订阅登录在页面中完成。实例以该账号目录中的 `auth.json` 为启动条件，登录完成后启动对应的 App Server；登录状态与服务状态分别观察。完整的登记、登录、停用和删除规则见 [AI 执行账号登记与管理页：Provider、执行账号与模型 API](../accounts/backend-registration.md)，实例部署见 [Provider 运行时的安装、依赖更新与 Codex App Server 部署](../providers/runtime-installation.md)。Home 使用登记的完整执行账号 ID，展示规则见 decision_e30897dd3dc3。

新增账号不改变已有账号的 `account_id`、路由 ID 和会话记录。

## 统一账号选择

在全局账号操作中，先按账号 ID 精确查找，未命中时才识别路线别名。已绑定会话仍在其 Provider 内解析路线。

跨 Provider 的归属规则见 [执行账号的统一账号选择](../accounts/execution-accounts.md#统一账号选择)。Codex 配置中的路线先匹配本 Provider 的登记项。另一个账号的 ID 即使与这里的路线同名，也不能改变本次选择的计费范围。

账号选择是 Execution 的独立策略，输入为后端、模型/推理强度、账号种类及计费范围和账号观察；不负责修改 Session。Resident 执行设置的 account_selection 只有 auto 和 fixed。auto 不代表某个优先账号，fixed 才是明确固定账号。已有明确路线且无自动选择意图的 Resident 保持固定，已有 Session 不在升级时重建。

新会话选择已启用且符合计费范围与模型兼容规则的账号。明确登出、登录过期的订阅账号排除。按[统一账号选择](../accounts/execution-accounts.md#统一账号选择)排除额度耗尽和阈值关闭的订阅，优先选择有空位且剩余百分比最高的合格订阅。未知或过期读数不能排在已确认充足的账号前。固定账号及已建立的绑定按原配置执行。

现有会话有效时保持实际绑定，不能因其他账号余额更大而迁移。真实用量错误且开启故障切换时沿现有 RestartSession 幂等、等待在途工作、事务回滚流程保留有效上下文；自动路径使用 preserve，不能静默 compact、fresh 或重新投递结果不确定的业务。仅原有失败输入恢复规则可恢复已确认失败的输入。没有完整保留能力时保持原会话并报告等待原因。

新会话按 Resident 选择的 Provider、模型、账号模式和计费范围解析账号。已有会话沿用绑定。自动切换先在同类别内按设定的账号顺序寻找支持当前模型且满足额度条件的账号。允许跨模型时，再依次检查显式配置的“账号类别 · 模型”组合。保存设置不会重绑当前会话。
