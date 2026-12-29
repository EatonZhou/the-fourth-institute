# Kimi Code Provider 的 Session 接入

Kimi Code Provider 通过 Kimi Code 的 HTTP 会话接口与 WebSocket 实时流执行 Resident 请求。ExecutionService 拥有请求、输入投递与恢复状态；Kimi 服务拥有原生会话和进行中的 prompt；AgentData 保存 Portal 已观察到的规范消息、工具事件、用量与可移植上下文。

## 路线、配置与部署

Provider ID 为 `kimi`。账号分为三种：既有 `service`、绑定模型 API 的 `api_profile` 和原生订阅登录 `subscription_login`。服务账号继续使用空 route，API 账号的 route 默认为 account_id，通过 config.api_id 绑定支持 Chat Completions 的接口，彼此不共用服务配置。既有 Kimi 服务使用模型 API 登记（PostgreSQL `model_apis`）中 站点配置 `deployment.kimi.provider_profile` 指定的条目，默认条目为 `kimi_example`。网络探测使用这条路线的 `base_url` 加 `/models`，与实际服务地址保持一致。

对于既有 service 账号，`systemd/portal-kimi-code-config.toml` 是模型目录的来源，第一项为默认模型；`PORTAL_KIMI_CODE_DEFAULT_MODEL` 可以选择模板中已有的模型。执行适配器与服务启动都校验模型，未登记模型直接拒绝。运行配置按模板写入 Kimi 工作目录，密钥从登记的凭据引用读取，不进入消息或日志。运行时程序通过 `kimi-code-current` 选择，安装与切换见 [Provider 运行时的安装、依赖更新与 Codex App Server 部署](runtime-installation.md)。

既有 service 账号由 `portal-kimi-code.service` 管理。API 账号和订阅登录账号由 `kimi_account_runtime` 按需启动独立的回环 HTTP 服务，使用账号私有目录、动态端口和受管理的进程树；启动锁与进程记录使 Worker 交接后能够重新连接。Windows 独立后台在恢复执行前必须证明已经离开调用方的进程 Job；允许继续属于操作系统任务宿主的外层 Job，不能仅因存在外层 Job 就拒绝启动。仍在调用方 Job 中或无法观察归属时拒绝启动。原启动者退出后命名 Job 可能无法重新打开，停止服务时沿用已核验 PID 与创建时间的进程身份清理，不以未经核验的 PID 或程序名终止进程。API 账号的模型目录、默认模型、地址、附加请求头和密钥来自所绑定的 Model API，使用原生 openai 传输；不读取服务模板的 Kimi 模型。订阅登录账号的 OAuth 配置由 Kimi 自己维护，Portal 只向其中合并 Portal 工具 hook，不写入模型 API 配置。配置版本变化时，仅在所有会话空闲后重启该账号服务并保留原生会话文件；运行中拒绝重启，Stop 和追加输入仍可连接原服务。删除空闲且无引用的账号时停止其进程并移除目录。当前 HTTP 接口在本机回环地址提供服务，保持现有无需鉴权的运行方式；更改这项隔离规则需要单独决定。Kimi 状态和凭据目录按 Provider 声明纳入受限脚本的遮蔽范围。

既有 service 账号的“测试并完成”先检查实例模型 API 配置；缺少配置时直接说明缺项，不启动服务。配置齐备时由实例服务控制器在 Kimi 专属启动锁内幂等准备、启动共享服务，复用已运行实例，Linux 使用 enable --now 而非 restart，Windows/macOS 使用平台控制器。随后轮询共享服务的会话列表接口等待就绪（45 秒截止时间、单次请求超时 2 秒）；服务已启动不代表已经就绪，也不代表模型调用成功。本次启动或就绪等待失败时保留账号登记和授权并返回可重试的 account.service_not_ready；启动路径只移除本次新建的服务定义，不清除原有定义。API 账号和订阅登录账号仍沿用下述独立服务生命周期。

订阅授权支持中国区 `mainland-cn`（kimi.com）与国际区 `global`（kimi.ai）。登录弹窗先读取公开的区域选项，让用户明确选择账号所属区域；新流程默认建议中国区，已有流程按其原生授权链接显示当前区域。区域只作为 `CreateProviderAccountLogin.region` 传入原生 `POST /oauth/login`，不改写链接或凭据，也不改变其他账号的配置。相同区域的未完成流程复用，切换区域时由 Kimi 原子替换旧流程，Portal 同时更新授权码、链接和有效期。省略区域的指令调用保留原生区域选择行为，非 Kimi 账号不接受该参数。

## 公共执行流程

当前适配器消费原始 live 事件与 snapshot 契约，可安装版本的兼容范围及恢复方式由运行时更新 Design（[Provider 运行时的安装、依赖更新与 Codex App Server 部署](runtime-installation.md)）统一规定。`server_hello` 接受声明版本 1 或 2（未声明时按 1），其他声明版本明确拒绝；声明数字本身不能证明原始事件订阅可用。2.4 系列仍保留原始事件订阅，即使握手声明为 2；仅支持 transcript 的接口不因此获得兼容承诺。只有本次订阅 ack 明确提供 accepted_subscriptions、code 为 0（未给出时按 0）且列表包含目标 Session，才报告订阅已就绪。缺少该字段视为不支持原始事件订阅；空列表、不含目标或失败 code 均拒绝。HTTP/WebSocket 能连接或空成功 ack 都不能代替订阅确认，也不能把残缺内容判为完整回答。

`KimiBackend` 继承 `NativeSocketBackend`。公共流程负责上下文种子、操作分派、事件交付、输入绑定、取消、交接和错误续接，以及结束后的用量与压缩记录。Kimi 客户端负责把这些动作映射到原生 HTTP 与 WebSocket 协议，工具网关只在本次执行期间绑定。API 账号的客户端、工具目录、wire 日志和用量读取均跟随账号 home；创建或 fork 后保存 session 到 route 的映射，旁路输入泵与取消使用同一账号。已有会话不可通过改 route 原地跨账号迁移。

只有 `create` 或 `turn` 可以建立缺失的原生会话。`fork` 和 `compact` 缺少历史时明确拒绝，`release` 不会创建空会话。跨 Provider Fork 与 RestartSession 使用 AgentData 中的可移植上下文作为新会话的种子，来源系统指令不作为用户历史复制。

一轮输入提交后，Kimi 返回原生 prompt ID。适配器把该 ID 写入输入投递与恢复记录，后续事件和控制使用同一身份。运行中追加输入由 Kimi steer 接口提交；客户端记录追加 prompt 与目标轮次的对应关系，处理其终态时不会提前结束父轮次。

## 实时事件与回答

Kimi 的工具结果可以包含会话媒体引用。适配器在交付工具完成事件时，通过当前 Kimi 服务的同一会话读取图片，校验内容类型、字节和像素上限，转换为带格式的图片块供 Harness 和历史记录使用。实时流与 transcript 使用同一转换，重复观察已交付的帧不会再次下载。外部图片网址只作为引用保留。会话图片已过期或内容无效时，记录图片不可读的提示，保留其他内容和工具原始成功或失败状态，当前轮继续执行。

客户端连接 `/ws` 接收实时事件，转换为统一的消息、推理、工具和子 agent 事件。消息使用 Kimi 的稳定块 ID；只有完整块进入规范历史，文本增量用于过程展示。子 agent 事件驱动独立步骤序列与进度卡片。客户端已经发送的 `turn/completed` 直接交给 Harness，Backend 不再补发第二次完成事件。

连接断开后尝试重新连接；同一断开期间只报告一次 `portal.stream_gap`。无法连续恢复的流会使尚未完成的文本失效，并发出 `provider/traceGap`。状态快照用于判断 prompt 的运行状态。Worker 脱离后重新附着，在该 prompt 结束时按原 prompt ID 读取持久消息中的完整回答，以新的完整消息追加到 AgentData；已显示的实时内容保持不变。恢复条目使用稳定身份，重复恢复不会覆盖先前消息，也不会把其他 prompt 的回答或历史推理带入本轮。

## 交接、错误与取消

Worker 交接请求使客户端脱离并抛出 `KimiCodeDetached`，原生 prompt 继续运行。新 Worker 按检查点中的 prompt ID 调用恢复路径。恢复路径先补回同一 prompt 的完整回答；完整实时回答已经送达时不再追加同一回答。原生 prompt 结束后仍没有可交付回答，才报告恢复事件并以 “continue” 续接；原输入不重发。临时网络失败进入公共 Provider 恢复循环，受恢复预算约束。

取消调用 Kimi 的会话 abort。压缩等待同样检查取消和交接：取消终止操作，交接释放 Worker；服务不可用时不会无限占住执行槽。

已提交 prompt 的快照读取允许短暂断连；连续不可读的观察窗口限为 60 秒（单次 HTTP 读取另有超时）。成功读取重置该窗口，Worker 交接仍优先释放观察者并保留原轮次。超过窗口报告 `provider_observation_lost`：这是本地原生服务的执行观察丢失，不能据此宣称业务成功、原生执行已被取消或上游模型网络故障。公共续跑策略拒绝对此错误再发 continuation；恢复须先核对原会话与已发生副作用，不能重发原输入。

## Portal 工具

`kimi_portal_tools` 和 `kimi_tool_gateway` 通过 MCP 与会话 hook 把模型工具调用对应到本轮执行。Worker 依据本轮授权目录执行工具并完成 Harness 后处理。缺少可归属的会话时工具拒绝执行。工具在调用时实时交给 Harness，不等轮次结束才报告。

Resident 的 `allow_subagents` 决定是否提供 Agent 与 AgentSwarm。工具开关、系统指令和本轮身份随请求传入；工具网关在轮次结束时解除绑定，后续轮次重新登记。

## 订阅额度

订阅账号的额度观察来自其原生 HTTP 服务的 `auth` 与 `oauth/usage`。原生服务拥有区域路由和 OAuth 凭据，Portal 不自行向中国区或国际区另建查询通道。观察只连接已运行的账号服务，不创建 Session 或发起模型推理；API 与既有服务账号仍按所绑定模型 API 的余额观察。

原生 5 小时、7 天、月度总额度和月度编程额度的已用比例转换为 Portal 标准剩余百分比，并保留各自重置时间。可选窗口不补造读数；失败与无效结果保留上次采样并标记过期，不把未知当零，也不根据额度查询失败推断登录失效。订阅额度采用统一百分比保护策略（[ExecutionService 执行账号：目录、额度观察、接单阈值与调度设置](../accounts/execution-accounts.md)）；Home 以 5 小时和每周两项为摘要，详情仅展示节点相关信息（[ExecutionService 执行账号：目录、额度观察、接单阈值与调度设置](../accounts/execution-accounts.md)）。这项额度查询与逐请求 token 账本、每日历史用量互相独立。

## 压缩与用量

自动压缩和手动压缩都只记录 wire 日志中实际存在的压缩历史。`compact` 在已有会话上执行，比较操作前后的原生压缩引用；没有新压缩时返回 `nothing_to_compact`，不写入无法用于 Fork 的不透明检查点。压缩记录包含可移植的替换历史，重复引用不会重复登记。

每轮结束或失败后的清理阶段，适配器从原生记录读取模型请求用量，逐条写入公共账本。某条用量事件发出失败时记日志并继续处理其余请求。公共基类负责读取失败的处理与日志，Provider 只负责原生格式解析；不以会话累计值推算本轮消费。

实现入口是 `management_portal/execution/providers/kimi/backend.py`、`management_portal/execution/providers/kimi_code_client.py`、`management_portal/execution/providers/kimi_live_events.py`、`management_portal/execution/providers/kimi_code_server.py`、`management_portal/execution/providers/kimi_portal_tools.py`、`management_portal/execution/providers/kimi/tool_gateway.py` 和 `management_portal/execution/providers/turn_usage.py`。用量、压缩和上下文继承的公共规则见 decision_b1ab45c4b3ec；运行时安装见 [Provider 运行时的安装、依赖更新与 Codex App Server 部署](runtime-installation.md)。

## API 账号宿主与参数支持

Kimi API 账号的独立原生宿主负责生成账号配置、取得 Registry 的 Chat 连接合同和管理模型协议桥生命周期。配置仍由账号目录唯一拥有；订阅账号只安装 Portal 工具，不重写原生认证和配置。宿主继承访问登记所需的实例管理环境，实际 Kimi 子进程重新构造过滤后的 Resident 环境，不继承数据库地址或 Portal 身份秘密。

Google Chat 兼容接口不支持原生 SDK 自动发出的 prompt_cache_key 时，使用 Registry 明确的缓存提示合同，由现有模型协议桥投影该非业务字段。消息、工具和其他请求字段与原生响应保持不变。账号宿主持有短期回环能力凭据并在退出时关闭桥；配置中的连接不依赖发起它的 Worker 存活。旧宿主仅在该账号原生会话全部空闲时换代，有活跃工作时延后，不终止其他账号或订阅服务。

## 额度窗口投影

订阅额度观察由 Kimi 原生 OAuth usage 接口提供。每个窗口保留原生标识、真实时长（分钟）、剩余百分比及重置时间，并随调度额度投影完整传递；展示方按时长识别周窗口，不维护 Provider 专用窗口名列表。`limit7d` 的时长为 10080 分钟，`limit5h` 为 300 分钟。月窗口没有固定分钟数，不能用月额度或最小剩余值代替周剩余。供应商未提供周窗口、观察失败或过期时不推算周百分比。

## 受限纯文本请求

`execution_constraints` 要求 `text_only` 严格为 `true`、`context` 为 `fresh`，可选的 `version` 为描述标签。受限请求只接受文本。它可使用无状态 Session，也可使用仅绑定当前 Resident 与这条输入的独立 Session。后者只供同一输入恢复，必须没有继承会话或 Fork 上下文。最终 NativeOptions 强制 tools=[] 和 manual；Portal 不提供工具目录。Kimi 2.4.1 的 snapshot.agent_config 仅投影 model，不能用缺失的 tools/permission_mode 字段判断限制是否收敛，也不能把 manual 或空 profile 当作无工具证明。

运行中的原生服务须通过 tools 接口明确声明 `portal_deny_all_version=1`。客户端提交前核验能力，在同一 prompt 提交中设置 deny_all_tools=true；原生服务在入队前持久安装不可放宽的通配 deny-all 策略，覆盖现有与后来注册的 builtin、MCP 和其他工具。回执必须包含与实际 session_id、prompt_id 完全相符的 `portal_tool_policy`，policy=deny_all、effective_tools=[]、source=kimi.native.prompt。Provider 适配器仅传播客户端核验过的原生回执，不自行补造 session_tools 成功凭据。

缺少能力在提交前明确拒绝；已得到 prompt 身份但回执缺失或不匹配时先保留实际原生身份，再失败，禁止自动重发。受限请求不进入 Provider 错误 continuation，也不从恢复分支再发 continue。一次 Portal prompt 提交不等同于供应商实际只有一次 HTTP 推理请求；业务验收须核对真实轮次用量/事件，不能用隔离协议测试替代实际账本。

2.4.1 的 deny-all 原生修订由 `kimi_runtime_patch` 对已知上游 SHA 校验并可重复构建，安装器在独立版本目录应用与验证，不修改正在运行的安装。正式运行时准备与更新会识别上游版本相同但本地修订缺失的情形。该修订激活须在 Execution 与原生会话均无活跃工作时进行，否则保留 pending，不为部署修订停止或重放原业务。未知上游内容拒绝套用补丁；服务是否实际加载能力，以运行服务的协议声明及 prompt 回执为准。
