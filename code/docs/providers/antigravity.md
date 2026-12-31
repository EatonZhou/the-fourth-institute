# Antigravity Provider 的 ACP 会话与订阅账号接入

## 职责与边界

Antigravity 是独立的 Agent Backend，使用 Google 官方 Antigravity ACP 运行时。Google 负责模型推理、工具循环与原生会话存储；Portal 负责账号路由、执行调度、工具授权、上下文注入和事件归一化。订阅登录走官方个人 Google OAuth，是否可用以及模型额度由 Google 账号权益决定，不将订阅转换为通用 Gemini API Key。

Provider 按统一能力协议声明 create、turn、compact、release、模型选择、权限预设、Portal 工具、原生工具事件及上下文用量。compact 向已有会话发送原生 `/compact`，只有该会话宣告了这条命令、且原生会话记录里出现新的上下文检查点时才算完成，并经 `record_native_compaction` 记录。支持经 Portal 接收并暂存的图片。启用会话控制时支持运行中追加输入。未验证的 fork、原生子代理、音频与视频入口不对外声明。模型目录从当前账号的原生会话响应发现并短时缓存，不维护模型名称白名单；模型变体使用原生 ID，不虚构独立推理 effort。

普通轮次与手动压缩共用原生检查点读取路径。发送 prompt 前记录本会话的最后一步索引；收到用量更新和 prompt 结束（包括中断）时，按索引取得新增且已提交的 Cortex checkpoint。每条原生摘要按其时间写入 Agent trace，之后的片段保留在摘要之后。会话 ID 和步骤索引共同标识检查点，同一轮内摘要文字相同的两次压缩仍各有一条记录。

## 官方运行时与账号

运行时安装复用统一 Provider 更新入口，从 ACP registry 读取版本与分平台清单，只下载 Google 发布主机的二进制归档，核验 SHA-256，并拒绝归档路径越界与符号链接。暂支持 Linux、Windows 的 x86_64 与 ARM64；macOS 的原生凭据隔离尚未确认，不开放安装。隔离环境中的 ACP initialize 握手成功后才标记可激活版本。运行时安装和握手不调用模型。

每个 subscription_login 执行账号拥有独立 GEMINI_HOME；原生登录凭据、设置和会话记录留在账号目录。Portal 不解析、搬运或返回 OAuth token。登录通过已有账号登录管理器启动独立子进程，复用取消、过期、跨服务进程提交与状态检查协议。

只有显式登录流程可等待浏览器授权。普通执行或目录查询发现需要交互登录时立即报错。Google Antigravity 页面显示一次性授权码时，用户将其粘贴到 Portal 的授权码输入框，原生登录进程接收该码。只有本次授权链接的 redirect_uri 指向 HTTP localhost 或 127.0.0.1 时，页面才提示在本地回调打不开时提交完整地址。接收进程校验回调协议、主机、端口、路径和 state 后，仅转发给原生本地回调服务器。原生运行时负责令牌交换和登录确认。授权码和回调地址不写入登录状态、审计回执或日志。

Google 可能在登录成功后要求账号持有人进一步验证。原生错误报告明确返回 403 和 Verify your account to continue 时，执行记录保留固定错误类别及原生会话引用，接入测试提示持有人完成验证后重试。验证入口只从该次测试原生报告中的 VALIDATION_REQUIRED 读取，限定 Google 登录验证地址和 Gemini Code Assist 的成功回跳地址。验证链接不写入执行结果或测试日志，页面不自动打开链接或重复调用模型。

账号监测必须从原生认证结果观察登录状态，不能用运行时安装完成或通用健康检查的 ok 推断已登录。认证探测遇到交互授权立即结束，异常保留为未知，不伪造登录成功或退出。登录失败只对外返回固定分类说明（授权超时、授权码交换失败、账号资格、接入初始化或网络失败）；不保存或回显原生错误正文中的账号与凭据。

## 订阅额度观察

账号监控收到全量显式刷新请求且尚未到额度查询时间时，先读取模型目录缓存。缓存缺失或过期时，按账号独立执行十分钟一次的持久限频，使用隔离的 ACP 会话经认证和 `session/new` 读取模型选项。探测不加载 Resident 历史，不提交 prompt 或 `/usage`，也不占用额度查询的准入时间。普通页面读取和后台轮询不会触发这项探测。

执行账号适配器先完成原生认证，复用独立的额度观察会话。账号具备本地凭据且 CLI 帮助列出独立的 usage 子命令时，优先通过 `agy usage --json` 读取结构化额度。旧版运行时通过 ACP 的 available_commands_update 宣告 usage 后，才能向观察会话发送 `/usage`。缺少该命令时沿用旧版 CLI 额度查询或账号的原生额度摘要。额度查询独立于 Resident 对话，不调用模型。

Antigravity 适配器将原生结构化分组或 ACP 报告 Quota Limits 中的模型组、窗口名、有效剩余比例、UTC 重置时间及采样时间转换为统一 rate_limits。Home 与账号详情使用公共额度组件。禁用窗口不生成进度条，绝对单位、未知格式及异常值不得转换成 0% 或 100%。已发出的查询失败时保留失败状态，等待账号监控按准入间隔重试，避免同轮重复请求。页面只显示固定错误说明，原始响应和凭据留在适配器内。

认证状态与额度读取分别判定：认证成功后额度查询失败不能被解释为退出登录；认证本身未能确认时保持原有未知语义。采集频率沿用公共账号监测器，不由浏览器标签页分别启动原生进程。此观察提供展示数据，不改变该账号的调度额度保护策略。

## 会话与输入交付

账号服务通过 ACP stdio 与 Google 运行时通信。每次执行独占一条通往账号服务的连接。Provider session ID 与账号路由构成持久绑定。后续 turn 通过 session/resume 或 session/load 恢复同一原生会话，历史由 Google 管理。session/load 发出的历史消息不得重复进入 Portal 当前轮事件流。跨 Provider 迁移复用统一可移植上下文种子，不能复用其他 Provider 的 session ID。

每次 session/new 或 session/load 都注入当前完整系统规则，并重新安装本次执行的工具端点。当前用户输入只通过一次 session/prompt 提交。提交前记录执行 ID 和交付状态；连接中断后无法确认执行状态时，禁止自动重发，避免重复工具副作用。已完成检查点可复用结果。turn 没有固定总超时；取消通过 session/cancel 交付，清理等待有界，取消后的回答不作为成功结果。

启用会话控制时，Worker 按领取顺序发送运行中追加的输入，在单独的线程按请求 ID 等待回执。等待队列有界，满时暂停领取。写入连接后仍需等到对应的原生回执才能报告投递结果。

账号服务只允许持有当前会话的连接追加输入。Google 运行时收到下一条 session/prompt 时可以结束上一条请求，后台工作流仍会继续。只要还有原生请求执行中，账号服务就允许继续追加。收到取消或最后一个请求结束后关闭入口，在所有追加请求的回执发出后才释放主请求。同步工具仍可能在返回后才处理新输入。

ACP 的 session/load 只恢复原生会话，不能接回另一个进程正在执行的 session/prompt。未完成轮次即使已有 session ID 和 turn ID 也不声明可交接；正常滚动换代时，原 Worker 在有效租约下运行到本轮结束并提交结果，不受普通排空时长限制。原 Worker 停止领取新任务后仍接收本轮的追加输入，包括换代前已排队和换代期间提交的 Inject。收到取消请求或失去执行资格后停止领取轮内输入。资格丢失、租约到期、显式进程退出、Manager 自身退出及整站停止仍受统一的隔离与退出预算约束。已持久化完成回执可由新 Worker 补交，不能因此重发 prompt。prompt 发出后的 stdio 断开与旧 prompt_sent 恢复拒绝统一返回 provider_outcome_unknown，界面说明“模型执行结果不确定，未自动重试”；明确的 ACP 错误响应、用户取消和执行资格错误仍保留各自分类。

宿主回收原生进程并等待传输任务结束后关闭各管道。子进程已经关闭读端时，写端清理遇到 BrokenPipe 仍继续关闭剩余句柄。

## 工具权限与事件

Portal 为每次执行创建仅监听 loopback 的临时 HTTP MCP 服务，使用随机 Bearer 凭据，只发布该 Resident 当前获准的工具目录，并通过统一分派器执行权限检查。端点随执行关闭；凭据不会作为用户配置持久化。

原生文件与命令工具只向 owner 且选择 Full Access 的执行开放。其他权限档或 Portal tools only 预设使用原生 enabledTools 空集合禁用内置工具，并拒绝原生权限请求；仍可使用获准的 Portal MCP 工具。ACP 的 session/request_permission 同样用于 MCP 工具。适配器按请求的工具元数据识别本轮私有 portal 服务及已提供的工具名；匹配且会话一致、执行未取消时允许 allow_once，随后仍由 Portal 分派器以当前 Resident 身份逐次鉴权。此允许不依赖原生工具权限；工具标题不能代替 MCP 服务与工具身份，未提供的工具和其他会话不能借此放行。即使 owner 也只逐次允许 allow_once，不持久化宽泛自动授权。原生子代理与原生交互问答工具禁用，交互与授权继续走 Portal 既有入口。此边界不宣称提供操作系统沙箱。

流式文字、推理、工具开始与完成、上下文占用和最终用量归一到统一执行事件与 Harness 观察入口。普通对话中，首次观察到新的工具调用时，先将此前积累的非空正文作为一条中间回复交付，再报告工具开始。同一调用后续的进度、完成或重复通知不切分正在生成的回答。最后一次新调用之后的正文独立归档为最终回答。若缺少最终回答，已交付的中间回复仍然保留，执行沿用缺少最终回答的处理流程。

ACP 正文按消息标识分段。同一标识的文字片段连续拼接，出现新的明确标识时先交付上一段。未提供标识时仍按新工具调用和轮次结束划分。模型明确提供的命令摘要（原生 run_command 的 toolSummary）和正在进行的步骤标题（原生 update_steps 或 ACP plan）按原文进入中间回复。相同调用的重复通知、未变的当前步骤、与该步骤相同的摘要及连续相同的进度文字不重复交付。工具调用和结果保留在活动中，命令行、待办列表、推理片段和压缩过程不生成中间回复。进度文字不计入最终回答。

工具终态由适配器统一归一。同一调用 ID 的开始与最终完成各交付一次，已完成调用不能被后续进度或重复更新重新打开。ACP 可能在任一并行工具报错时将所有未完成工具一起标为 failed，随后仍补发其他工具的实际结果；因此 failed 暂存至 session/prompt 正常返回，仅仍为失败的调用归档为失败，已恢复并完成的调用以实际结果归档。恢复后的结果不得继承此前批次错误的输出。中断或交付不确定时不把暂存状态伪造为确定终态，也不重发输入。通用 Segment 的内容不可变校验保持严格。
未知客户端方法明确拒绝；原生错误保留错误码和可行动说明，不直接暴露可能包含凭据的诊断正文。当前轮原生记录确认 INVALID_ARGUMENT（HTTP 400）时，错误类别为 provider_bad_request，禁止自动重放。若本轮已发起工具调用，提示先核实已生效的操作，只继续未完成部分。

## 用户入口与验证边界

管理页的 AI Backend 提供 Antigravity 账号登记、准备运行时、Google 登录和测试；Resident 的 Backend 设置复用统一账号、模型与迁移入口。运行时已安装、账号已登录、模型可列出和真实调用成功是分别观察的状态，不互相代替。

## 依据

- [ACP registry 的 Antigravity 官方分发清单](https://github.com/agentclientprotocol/registry/blob/main/antigravity-acp/agent.json)
- [Google Antigravity 的 Zed/ACP 接入](https://antigravity.google/docs/ide/extensions/zed)
- [ACP 协议](https://agentclientprotocol.com/protocol/overview)

## 与共享协议的对应关系

- **Provider 能力与原生会话协议**：只声明经适配器实现并有契约测试的能力。ACP 输出先转换为公共工具事件；文件修改转换为 edit/write 的规范参数，并在 turn/completed 前通过公共 ToolEditArtifacts 记录本轮修改。主会话上下文同时更新执行状态、发送 thread/tokenUsage/updated 并交给 Harness 观察；整轮结算用量另存 BackendResult。
- **业务执行请求与观察协议**：在发送前保存 prompt_sent 防重放标记，但这不是原生接收回执。只有当前 prompt 的输出、工具/权限请求或成功响应构成接受证据时，才 bind_input 并发布 turn/started。结果包含稳定 turn_id；已完成恢复点保存可用工具名称，补交结果时不重新调用模型。
- **Worker 持有资格与恢复协议**：中断目标必须同时匹配账号路由、session ID 和 turn ID，旧轮的停止请求不能影响新轮。执行回调中的资格丢失或控制服务故障必须从 ACP 读取线程原样传给 Worker，不能改写成 Provider 错误或触发模型重试。首个失败保持原始原因。当前适配器不声明 handover_keeps_turn；原生会话可恢复不等于运行中轮次可无损接管，交付不确定时明确失败。
- **身份、HATG 与资源授权协议**：工具来自本次 BackendInvocation，权限由当前 Resident 的既有分派器判定；MCP 的临时传输凭据不授予任何额外资源权限。账号安装与登录仍走对应 HATG 指令，用户的自然语言同意不能替代有效 Portal 凭证。
- **模型 API 与 VM 代理协议**：本 Provider 使用 Google 原生 ACP 账号运行时，不注册为直连 Model API，也不提供 VM 代理能力。网络环境沿统一账号出口配置，不能用模型请求转发或隐式账号切换替代原生协议。
- **服务代次与发布完成协议**：代码发布使用共享 Dev→Release 控制面并核对激活回执；Provider 运行时安装由运维 Lineage 的管理员通过 `GetPortalOperationBinding` 取得 `install_provider_runtime` 的绑定，再以 `RunScript` 传入 `arguments.provider` 安装指定运行时。代码健康、运行时安装、登录、真实模型调用分别验证，不能相互替代。

## 图片与普通附件

账号媒体能力是原生 initialize 的已观察事实。显式账号目录探测及真实执行建立会话后由适配器保存；页面、列表和路由读取能力时只读该事实，不启动 ACP、认证或原生会话。模型列表缓存的过期不自动使页面发起探测，最近的原生能力事实可继续用于展示；未观察、旧格式及损坏缓存保持未知，不据此授予媒体输入许可，也不推断账号登录状态。每次真实执行仍按当前 initialize 响应校验媒体能力，在输入交付前拒绝不支持的图片，不能依展示快照绕过校验。

输入遵循统一的 `ExecutionRequest.input_media` 和 Resident 附件协议。Provider 声明 `media=True`，账号目录的媒体能力取自 ACP initialize 的 `agentCapabilities.promptCapabilities.image`；旧的固定 false 缓存不再沿用。统一聊天投影据此开放图片与附件入口，无 Antigravity 专用上传分支。

图片在 Portal 上游完成身份鉴权、格式验证和消息级暂存；Adapter 将本次图片编码为 `session/prompt.prompt` 的 ACP `image` 块（`data` base64、`mimeType`），与本次文字一起且仅发送一次。新会话和恢复会话使用同一输入路径；已完成恢复不重读过期图片，不确定投递不重放。每次 initialize 再校验 image 能力；不支持、文件缺失、格式或预算不符在 prompt_sent 检查点之前失败，不静默降级成文字。

当前图片边界：PNG、JPEG、WebP 保留字节；静态 GIF 转 PNG。官方 1.4.5 SDK 的 Image MIME 集合不接受 GIF，原生 ACP 解析器会跳过无效 Image，所以动画 GIF 明确拒绝并提示按需上传 PNG 帧。单图最多 20 MiB、单轮图片合计最多 40 MiB（转换后同样检查）、最多 20 张；这些是 Portal 的传输预算，不是 Google 模型窗口。只接受已授权的本地暂存图片，不由 Adapter 下载任意 URL。模型本身的视觉能力和账号可用性仍以上游实际响应为准。

普通文件沿用公共协议：接收端鉴权后生成 `[file: /absolute/path]`，通过本轮文字传到 ACP，由原生文件工具或当轮已授予的 Portal 读取工具读取。Adapter 不从任意用户文字提取路径并自动嵌入文件内容；不扩大文件权限。在仅 Portal 工具模式下，读取仍受本轮工具目录和 Resident 资源权限控制。上传附件不等于 PDF、Office、压缩包等任意格式已自动解析，文件解析取决于可用工具。

验证覆盖媒体能力到通用 composer、接收与暂存、原始上传删除后的图片、新建与恢复会话的 ACP image 字节、静态 GIF 转换/动画拒绝、缺失/越界/无效输入、旧目录刷新，以及 TXT/CSV 附件引用经真实子进程和 HTTP MCP 回传内容。另用隔离空 GEMINI_HOME 对已安装官方 ACP 1.4.5 做 initialize，确认 image=true；此项不登录、不调用 Google 模型。协议模拟与本地握手不替代 Google 在线识图/文档理解验收。
