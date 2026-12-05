# Portal Provider 上游软件资料

下表按 Portal 实际接入的软件列出上游文档、源码和发行记录。排查升级时，先核对运行中进程的发行版和版本，再核对该版本提供的协议、权限与配置。Portal 的统一执行契约见 [Provider Adapter 的统一执行、事件与中断契约](adapter-contract.md)，安装与激活流程见 [Provider 运行时的安装、依赖更新与 Codex App Server 部署](runtime-installation.md)。

## 软件简介

- [Antigravity 官方概览](https://antigravity.google/docs/overview?tab=cli)用实际任务展示桌面应用、终端和编辑器里的用法。比如把失败的测试交给终端里的助手，它可以运行测试、找出出错的代码，并给你看它做了哪些修改。
- [Claude Code 官方概览](https://code.claude.com/docs/en/overview)介绍这款编程助手能做什么，以及如何从终端、IDE、桌面应用或浏览器使用它。Portal 通过 [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview) 在程序中调用它的工具和会话能力。
- [Codex CLI 官方简介](https://developers.openai.com/codex/cli/)介绍如何在终端让 Codex 阅读仓库、修改文件和执行命令。Portal 使用 CLI 提供的 [App Server](https://developers.openai.com/codex/app-server/) 服务模式来管理对话和每轮执行。

## 接入文档、权限与发行记录

| 软件 | 在 Portal 排查什么 | 上游资料 |
| --- | --- | --- |
| Antigravity | 注册表中的独立 ACP 服务端与 CLI 内置的 `agy acp` 有各自的发行入口。核对工具权限、ACP 握手和会话请求。 | [CLI 权限](https://antigravity.google/docs/cli-permissions) · [ACP 接入](https://antigravity.google/docs/ide/extensions/acp/) · [独立服务端分发清单](https://github.com/agentclientprotocol/registry/blob/main/antigravity-acp/agent.json) · [CLI 发行记录](https://github.com/google-antigravity/antigravity-cli/releases) |
| Codex CLI / App Server | 核对线程、轮次、服务端审批请求和沙箱设置。Portal 的账号级会话接入见 [共享 Codex App Server 的会话与 turn 协议](codex-app-server.md)。 | [App Server 协议](https://developers.openai.com/codex/app-server/) · [源码及版本记录](https://github.com/openai/codex/releases) |
| Claude Code / Claude Agent SDK | 核对权限模式、工具审批回调和会话恢复。排查版本差异时分别记录 SDK 和实际启动的 CLI 版本。Portal 接入见 [Claude Code Provider daemon 与 Session 接入](claude-code.md)。 | [Claude Code 权限](https://code.claude.com/docs/en/permissions) · [Agent SDK 工具权限](https://platform.claude.com/docs/en/agent-sdk/permissions) · [CLI 发行记录](https://github.com/anthropics/claude-code/releases) |
| Kimi Code | Portal 安装的是 npm 包 `@moonshot-ai/kimi-code`。按安装版本核对会话服务、工具审批和配置；Portal 的 HTTP、WebSocket 与工具网关接入见 [Kimi Code Provider 的 Session 接入](kimi-code.md)。 | [厂商仓库中的软件说明](https://github.com/MoonshotAI/kimi-code/tree/main/apps/kimi-code#readme) · [npm 版本记录](https://www.npmjs.com/package/@moonshot-ai/kimi-code?activeTab=versions) |
| DeepSeek Harness | 安装时一并核对 `@deepseek-ai/dsh`、`@deepseek-ai/dsh-llm` 和后者声明的 Cordis 依赖。Portal 会话接入见 [DeepSeek Harness Provider 的会话接入](deepseek-harness.md)。 | [厂商源码与说明](https://github.com/deepseek-ai/deepseek-harness) · [CLI 版本](https://www.npmjs.com/package/@deepseek-ai/dsh?activeTab=versions) · [LLM 包版本](https://www.npmjs.com/package/@deepseek-ai/dsh-llm?activeTab=versions) |
| OpenCode | 核对每工具的 allow、ask、deny 设置，以及服务接口与客户端审批流程。 | [工具权限](https://opencode.ai/docs/permissions/) · [服务接口](https://opencode.ai/docs/server/) |

## Portal 当前使用的 Antigravity

启用 CLI 路由的账号使用 `agy acp` 创建 Full Access 会话。已有会话按创建时的运行时恢复，受限会话遵循适配器的权限规则。

回退新会话路由时，移除该账号运行目录中的 `cli-1.5.17/enabled`。保留同目录的程序和 `sessions/` 记录，已创建的 CLI 会话按原版本恢复。CLI 会话需要改为受限权限时，新建受限会话。

## Antigravity 权限与版本差异

Google 的 CLI 权限规则以动作和目标为单位，显式规则冲突时按 deny、ask、allow 的顺序裁决。没有匹配规则时，工作区内读取和 MCP 工具调用可有不同的默认处理；执行模式和工具权限配置也会影响结果。通过 ACP 运行时，需要确认的操作会向客户端发出权限请求。Portal 的 Resident 授权与 CLI 权限分别生效。[CLI 权限规则](https://antigravity.google/docs/cli-permissions) · [Portal 现行接入说明](antigravity.md)
