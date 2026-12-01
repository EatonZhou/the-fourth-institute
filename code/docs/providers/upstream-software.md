# Portal Provider 上游软件资料

查阅日期为 2026-11-26。下表按 Portal 实际接入的软件列出上游文档、源码和发行记录。排查升级时，先核对运行中进程的发行版和版本，再核对该版本提供的协议、权限与配置。Portal 的统一执行契约见知识库 `decision_425e428410e0`，安装与激活流程见 `decision_e587fe1c472e`。

## 软件简介

- [Antigravity 官方概览](https://antigravity.google/docs/overview?tab=cli)用实际任务展示桌面应用、终端和编辑器里的用法。比如把失败的测试交给终端里的助手，它可以运行测试、找出出错的代码，并给你看它做了哪些修改。
- [Claude Code 官方概览](https://code.claude.com/docs/en/overview)介绍这款编程助手能做什么，以及如何从终端、IDE、桌面应用或浏览器使用它。Portal 通过 [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview) 在程序中调用它的工具和会话能力。
- [Codex CLI 官方简介](https://developers.openai.com/codex/cli/)介绍如何在终端让 Codex 阅读仓库、修改文件和执行命令。Portal 使用 CLI 提供的 [App Server](https://developers.openai.com/codex/app-server/) 服务模式来管理对话和每轮执行。

## 接入文档、权限与发行记录

| 软件 | 在 Portal 排查什么 | 上游资料 |
| --- | --- | --- |
| Antigravity | 注册表中的独立 ACP 服务端与 CLI 内置的 `agy acp` 有各自的发行入口。核对工具权限、ACP 握手和会话请求。 | [CLI 权限](https://antigravity.google/docs/cli-permissions) · [ACP 接入](https://antigravity.google/docs/ide/extensions/acp/) · [独立服务端分发清单](https://github.com/agentclientprotocol/registry/blob/main/antigravity-acp/agent.json) · [CLI 发行记录](https://github.com/google-antigravity/antigravity-cli/releases) |
| Codex CLI / App Server | 核对线程、轮次、服务端审批请求和沙箱设置。Portal 的账号级会话接入见 `decision_3e8c2a7f91d4`。 | [App Server 协议](https://developers.openai.com/codex/app-server/) · [源码及版本记录](https://github.com/openai/codex/releases) |
| Claude Code / Claude Agent SDK | 核对权限模式、工具审批回调和会话恢复。排查版本差异时分别记录 SDK 和实际启动的 CLI 版本。Portal 接入见 `decision_3948ce9b9443`。 | [Claude Code 权限](https://code.claude.com/docs/en/permissions) · [Agent SDK 工具权限](https://platform.claude.com/docs/en/agent-sdk/permissions) · [CLI 发行记录](https://github.com/anthropics/claude-code/releases) |
| Kimi Code | Portal 安装的是 npm 包 `@moonshot-ai/kimi-code`。按安装版本核对会话服务、工具审批和配置；Portal 的 HTTP、WebSocket 与工具网关接入见 `decision_6b9e42f1c8a7`。 | [厂商仓库中的软件说明](https://github.com/MoonshotAI/kimi-code/tree/main/apps/kimi-code#readme) · [npm 版本记录](https://www.npmjs.com/package/@moonshot-ai/kimi-code?activeTab=versions) |
| DeepSeek Harness | 安装时一并核对 `@deepseek-ai/dsh`、`@deepseek-ai/dsh-llm` 和后者声明的 Cordis 依赖。Portal 会话接入见 `decision_276105b5d67b`。 | [厂商源码与说明](https://github.com/deepseek-ai/deepseek-harness) · [CLI 版本](https://www.npmjs.com/package/@deepseek-ai/dsh?activeTab=versions) · [LLM 包版本](https://www.npmjs.com/package/@deepseek-ai/dsh-llm?activeTab=versions) |
| OpenCode | 核对每工具的 allow、ask、deny 设置，以及服务接口与客户端审批流程。 | [工具权限](https://opencode.ai/docs/permissions/) · [服务接口](https://opencode.ai/docs/server/) |

## Portal 当前使用的 Antigravity

2026-11-26，Portal 发布了 CLI 1.5.17（提交 `103ea3fc`）。使用 `antigravity_one` 的新 Full Access 会话通过 `agy acp` 运行。已有独立 ACP 会话和新建的受限会话继续使用独立 ACP 1.5.2。升级复用了账号已有的登录状态。

真实 CLI 在正式适配器中调用了一次隔离的 Portal MCP 工具并返回随机校验值。新进程恢复该会话后能回忆上一轮结果。另行验证了系统上下文、模型与模式选择、取消后的下一轮，以及四个临时目录中的读写。开启灰度后，Release 健康检查和账号路由检查通过。

回退新会话路由时，移除该账号运行目录中的 `cli-1.5.17/enabled`。保留同目录的程序和 `sessions/` 记录，已创建的 CLI 会话按原版本恢复。CLI 会话需要改为受限权限时，新建受限会话。

## 独立 ACP 1.5.2 与 CLI 1.5.17 的黑箱对照

同一账号、临时目录、相同提示和 Portal 受限审批规则下，隔离工具每次产生一个只有调用成功才能得到的随机值。独立 ACP 返回结构化的服务名与工具名，工具执行一次，回答带回随机值。CLI 的审批请求使用合成名称 `mcp_portal_migration_probe`，此前的工具事件也未提供分开的服务名和工具名。工具执行零次，回答未带回随机值。两轮都以 `end_turn` 结束，因此轮次正常结束本身不足以证明行为一致。

在另一项隔离试验中，Portal 给每轮 MCP 服务分配随机名称，审批回调将 CLI 的工具名称与本轮服务和目录里的工具精确匹配，同时核对会话 ID。工具实际执行一次，并带回正确的随机值。这个办法只验证了获准 MCP 工具的正向路径。受限模式还需要独立约束原生文件、命令等工具。工作区自定义主 Agent 的两种隔离配置均未通过工具调用和专属指令标记的双重检查。Google 的 PreToolUse 钩子遇到进程错误会放行，因此单靠钩子无法承诺拒绝语义。[自定义 Agent](https://antigravity.google/blog/introducing-custom-agents) · [钩子失败行为](https://antigravity.google/docs/build-plugins)

两个方向的历史恢复均通过真实测试。在源版本的新会话里保存随机值、关闭进程，再由目标版本加载同一会话 ID 并从对话中回忆该值。此项覆盖文本上下文，图片、历史工具结果和运行中中断的跨版本恢复仍待单独验收。生产会话继续按创建时的运行时恢复。

## Antigravity 权限与版本差异

Google 的 CLI 权限规则以动作和目标为单位，显式规则冲突时按 deny、ask、allow 的顺序裁决。没有匹配规则时，工作区内读取和 MCP 工具调用可有不同的默认处理；执行模式和工具权限配置也会影响结果。通过 ACP 运行时，需要确认的操作会向客户端发出权限请求。Portal 的 Resident 授权与 CLI 权限分别生效。[CLI 权限规则](https://antigravity.google/docs/cli-permissions) · [Portal 现行接入说明](antigravity.md)

2026-11-26 隔离验证时，Portal 的运行时入口指向独立 ACP 1.5.2。候选 CLI 1.5.17 通过账号认证、会话创建、模型与模式选择，并完成普通对话。在该候选版本上传入 Portal 现用的 `_meta.antigravity.enabledTools: []` 后，临时工作区内的测试文件仍可被读取，全程没有权限请求。该结果仅覆盖本次版本、配置和工作区内读取。

同次验证中，CLI 连接了临时 HTTP MCP 服务，但握手缺少 Portal 检查的 `mcpCapabilities.http`。工具权限请求有可读标题，缺少 Portal 用于识别服务和工具的 `toolCall._meta.mcp`。按现有权限规则处理后，测试工具实际执行零次。该版本当次未发布。[CLI 1.5.17 发行记录](https://github.com/google-antigravity/antigravity-cli/releases/tag/1.5.17)

### CLI 1.5.17 每轮策略与扩展目录复验（2026-11-26）

| 验证对象 | 隔离结果 |
| --- | --- |
| 每轮配置加载 | 真实 ACP 进程成功打开由 `--cli_dir_name` 指定的每轮 `settings.json`。配置含显式文件读取拒绝规则，进程仍读回临时工作区中的随机标记，客户端收到零次权限请求。改用独立应用数据目录和显式启动设置的试验也读回标记。 |
| Portal 工具放行 | 仅为临时服务的单个工具配置允许规则，CLI 仍发出缺少结构化工具身份的确认请求。按受限会话原有规则拒绝后，工具调度次数为零。 |
| cwd 之外的目录 | 通过 ACP `additionalDirectories` 传入一个独立临时目录。完整访问测试会话读回目录内随机标记，并成功将相同内容写入该目录的新文件。Portal 的现有扩展目录映射回归测试 15 项通过。 |

现行扩展目录从当轮 Resident 身份和 Workspace 绑定计算；项目与知识库的资源操作仍按资源服务鉴权。上述试验使用临时文件，覆盖候选 CLI 的行为，未操作真实项目或知识库来验证原生写权限。独立配置文件可被打开，但尚未验证一种能同时落实原生访问限制和获准工具分派的 1.5.17 接入方式。
