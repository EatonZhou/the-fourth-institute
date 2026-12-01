# Provider 接入与上游资料

查厂商文档、原生工具权限、版本发布记录或 Antigravity CLI 的迁移实测，从[上游软件索引](upstream-software.md)进入。

## 按 Provider 查接入方式

- [Antigravity 官方产品简介](https://antigravity.google/docs/overview?tab=cli)介绍桌面、终端和编辑器里的用法。维护 Portal 时可查[ACP 接入规范](antigravity.md)。
- [Codex](codex-app-server.md) · App Server、会话与轮次。
- [Claude Code](claude-code.md) · Agent SDK、后台进程与会话恢复。
- [Kimi Code](kimi-code.md) · 会话服务、工具网关与取消。
- [DeepSeek Harness](deepseek-harness.md) · 模型路由、权限与会话进程。
- [OpenCode](upstream-software.md) · 上游权限与服务接口。

## 跨 Provider 的共同机制

- 安装或升级运行时，查[版本选择与激活](runtime-installation.md)。
- 排查执行、事件与中断，查[Adapter 契约](adapter-contract.md)，事件记录可对照[会话轨迹词汇](session-vocabulary.md)。
- 排查会话归属或派生，查[会话绑定](session-binding.md)和[Fork 的上下文继承](resident-fork.md)。
