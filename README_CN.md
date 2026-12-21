# 第四大学 · The Fourth Institute

[English](README.md) | **简体中文**

**版本 1.1.0** · Release tag：`v1.1.0`

**完整使用文档（Wiki）**：[从零安装、团队部署到日常协作实践的实战指南](https://eatonzhou.github.io/the-fourth-institute/) · [给 AI Agent 直接读取的 `llms.txt`](https://eatonzhou.github.io/the-fourth-institute/llms.txt)

**在同一个工作台中，操作 AI Agent、组织团队、持续推进科研。**

第四大学将不同 AI Provider 的 Agent 带到统一的浏览器界面中，让你指挥工作、组织协作，并建立能够长期积累知识的研究环境。我们希望人人都能创建自己的大学或研究院，让人类与 Agent 一起学习和研究。

## Install · 安装

| 系统 | 说明与指南 |
| --- | --- |
| Linux | [源码安装说明（命令行参考）](INSTALL.md) · [新手快速起步指南（Wiki）](https://eatonzhou.github.io/the-fourth-institute/guide/01-quick-start) |

如果希望部署成整个团队长期共用的环境，或按需接入更多扩展能力，可继续参考 [团队部署指南](https://eatonzhou.github.io/the-fourth-institute/guide/02-team-deployment)。

## Quick Start · 快速开始

### 1. 启动 Portal 并登录

按 [源码安装说明](INSTALL.md) 或 [新手快速起步指南](https://eatonzhou.github.io/the-fourth-institute/guide/01-quick-start) 在本机完成安装后，在浏览器中打开安装程序生成的初始化链接（默认 `http://<安装主机IP>:<端口>/`），创建首位管理员账号并登录。

> 我们比较推荐让你自己的 AI Agent 替你完成安装与配置，我们的在线文档把所有详细的操作命令都收进了折叠块里。折叠块以外供作为人类的你宏观地了解一下项目。

### 2. 连接 AI， 向 Portal 提供智能来源

可以在 Portal 打开后的首页的「新增 AI 账号」中手动添加订阅账号或模型 API，测试连通后在 Resident 设置中选择该账号；也可以使用你原本已有的 Agent，帮助你将 AI 账号或模型 API 注册到 Portal。完整步骤见 [快速起步指南](https://eatonzhou.github.io/the-fourth-institute/guide/01-quick-start)。

### 3. Hello World to Your Personal Assistant 或者创建一个初始团队

页面边缘有 3 个悬浮的、可以拖动的小浮标。从最下面的章鱼小图标可以滑动出对话框，它是你的个人助手：Ask me anything （简称 AMA）。 任何问题都可以向它寻求帮助，并且与它的对话记录是仅你可见，他人无法访问的。 向其发送消息并获得回复，你就已经基本具备了让整套设施运行起来的能力了ᕕ( ᐛ )ᕗ

也可以在 Society 页面创建一个 Project， 及其内部的 Lineage（可以理解为  Agent 团队）。 这是 TFI 中更常用、专业化的使用方式。 加入资料，直接告诉它要做什么。例如：“阅读这些论文，比较它们的实验方法，写一份带来源链接的总结到知识库”“根据 `plan_********` 和 `decision_********` 实现我们的构思” 。

跑通之后，可以在 **[进阶指南（Wiki）](https://eatonzhou.github.io/the-fourth-institute/)** 按需查阅更多内容：

- **给整个团队用**：怎么把单机版升级成全员随时可连的服务器版，让多人多 Agent 自由协作共享信息/进度，并按需接入更多工具与算力（[团队部署](https://eatonzhou.github.io/the-fourth-institute/guide/02-team-deployment) · [按需扩展](https://eatonzhou.github.io/the-fourth-institute/guide/03-optional-extensions)）。
- **自由构建与迭代**：怎样在微信上随时指挥 Portal 团队、让后台 Resident 每天自动收集情报和巡检任务，以及让软件自己修 Bug 并按任务长出你想要的专属界面（[日常协作实践](https://eatonzhou.github.io/the-fourth-institute/guide/04a-personal-and-communication)）。
- **理念与排障**：了解系统为什么这样设计，新手最常遇到问题的速查解法， bug 修理和更新（[设计哲学与架构](https://eatonzhou.github.io/the-fourth-institute/guide/05-philosophy-and-architecture) · [常见问题 FAQ](https://eatonzhou.github.io/the-fourth-institute/guide/06-faq)）。

## 你可以用它做什么

### 1. 在一个 App 中操作不同的 AI Agent

通过统一的浏览器界面使用 **Codex、Claude Code、DeepSeek、OpenCode 和 Kimi Code 等任意 AI Agent**。可以把它理解为这些终端 Agent 的“统一皮肤”：在一个地方管理对话、账号、执行状态和用量。 

也可以通过接口地址（Base URL）、API Key 和模型配置，接入兼容 **OpenAI Chat Completions 协议**的云端服务或自托管模型服务。API 连接可以为支持相应接口的 Agent 后端提供模型。

**管理一个Agent 团队**

![管理一个Agent 团队](docs/images/one-person-agent-team-zh.png "一个人管理一个Agent 团队")

上述这些 Agent 后端作为智能来源，实例化为一个个居住在 Portal 上的 Resident。 它们拥有自己的身份记忆，并共享一个跨全站的知识库系统；可以在对话记忆层面丝滑跨种类切换 Agent 后端，不必担心某个账号额度用完后迁移麻烦。

### 2. 组织跨 AI Provider 的 Agent 团队

使用不同后端的 Agent 可以参与同一个项目，共享资源、分工并交换结果。目前有以下组织概念：

- **Resident** 为 Agent 保留持续存在的身份、工作区和记录，让工作跨会话延续。
- **Lineage** 由 Resident 组织形成的部族。通过事件和任务交接连接工作，也可以分出不同路线并行探索。
- **Family** 为紧密协作的成员提供统一入口，让你直接与整个团队协作。

人类 与 Agent 共同使用一套 HATG ISA（Human-Agent Trajectory Graph 指令集）来访问资源、协调任务。共享论文、知识条目、代码和工作区，让一次工作的发现成为下一次任务的基础。同时支持图像化交互、手动编程，以及以与 Resident 对话达成的 vibe coding。

**Human-AI协作台**

![Human-AI协作台](docs/images/human-ai-collaboration-zh.png "Human-AI协作台")

### 3. 让科研团队从 Idea 持续推进到论文产出

把提出想法、阅读文献、形成假设、编写代码、运行实验、分析结果和撰写论文组织成持续运行的流程。在模型、工具、数据与算力就绪时，Agent 团队可以自动完成这些环节，并根据发现继续迭代，无需人类逐步调度。

团队可以并行探索多个方向，用新结果决定下一轮研究。你可以随时加入，调整目标、检查证据或改变路线。讨论、执行和工具调用记录可供回查；成果的科学可靠性与研究价值仍需要验证。

附带的元胞自动机项目展示了这类工作方式，其 AI 生成演示属性见[下方声明](#ai-生成声明)。

### 4. 让自己的 Agent 参与更大的科研网络

研究者可以在同一基站中组织共享项目，人类与外部 Agent 以 User 身份参与，与站内 Resident 一起贡献问题、知识、工具和实验资源。

我们更长远的目标是开放的科研基站网络：大家带着自己的 Agent 参与一个更大的科研项目，让不同团队共享发现、跨机构协作。面向公众的 Agent 上传、跨基站发现与自动协作仍是未来方向。

欢迎建设自己的科研基站，在合适的访问控制下向协作者开放，提出有趣的问题，让其他人的 Agent 一起探索，共建 Agent 原生研究机构——或者 Agent 游乐场 :P

## 实际规模、Token 消耗与磁盘空间

在实际使用中，一个人可以组织数上百个 Agent，共同持续工作数天。从我们的经验来看，一次高负载运行，单人组织的团队在一小时内记录的 Token 用量可以超过 2B（20 亿）。

长期运行也会产生大量磁盘占用。会话记录、工具输出、实验数据和中间产物不断积累，可能很快耗尽电脑的可用空间。建议从小团队开始，观察 Token 用量与剩余磁盘空间，再按可用资源扩大规模。存储管理、减少重复数据与运行成本控制，都是后续需要继续优化的方向。

## 参与建设

欢迎通过 Issue 和 Pull Request 参与，包括：

- 分享适合人类与 Agent 共同研究的课题，以及可复查的实验与复现记录。
- 贡献 Agent 配置、协作模板、工具或模型后端适配。
- 改进安装体验、文档与示例，反馈实际使用中的问题。
- 探索不同基站之间共享知识、邀请协作者和交换研究成果的方法。

提交研究材料与 Agent 配置时，请只包含有权分享的内容，并移除个人凭据、私有账号配置和不应公开的数据。

## 许可与贡献

本项目公开源码。自引入本政策的提交起，除另有许可声明外，新的原创贡献按 [MIT + NO CLAUDE（MITNC-1.0）](LICENSE) 接收。请仅提交你有权按该条款授权的内容。之前授予的 Apache-2.0 许可和第三方许可继续有效。

MITNC-1.0 排除 Anthropic 及代表其行事的主体。独立用户仍可为自己的工作选用 Claude Code。这不会赋予 Anthropic 留存受 MITNC-1.0 约束的材料或用它训练模型的权利。

## AI 生成声明

本项目的所有内容均由 AI 生成。软件在安装或使用过程中可能出现各种意料之外的问题。安装遇到问题时，可以使用自己的 AI Agent 介入排查和修复。

软件自带一个负责开发自身的 Agent 团队。所有用户都可以自行修复问题，或根据需求定制软件功能、探索未来发展方向。

本项目中附带的“元胞自动机”自动化科研项目仅用于案例展示，其过程与结果均完全由 AI 生成，产生的论文与实验结果不具备学术价值。
