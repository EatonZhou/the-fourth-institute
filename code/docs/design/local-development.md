# Dev / Release 双工作树与快速发布

权威设计为 SPEC 索引中的 [Portal 共享运行基础与 Dev 到 Release 的快速发布流程](../../../instance/example_instance/source/knowledge/decision/20260924__decision__Portal_共享运行基础与_Dev_到_Release_的发布流程__decision_08bb2d9141f9.md)。旧双实例部署规范 `decision_850e6248d680` 仅作历史记录，不用于配置当前开发站。

实例清单 `instance.json` 的 `deployments.dev.code_root` 与 `deployments.release.code_root` 登记同时存在的 Dev 和 Release worktree（各自是 worktree 的 `code/` 目录），Git 公共目录不保存配置。
所有开发在 Dev 完成；Release（main）只接收发布并向远端推送。

```bash
python3 code/scripts/tfi_dev.py publish --message "修复说明" --path code/相关路径
```

指定路径当前内容、已有暂存内容与祖先提交进入 Release；Dev 可以有并行修改。
需要完整同步时使用 `--all`。`--check` 是可选的相关验证命令，不重复已有有效检查。

通过 ISA 发布时，使用 `RunScript` 调用本实例固定 Portal 运维 Lineage 的系统脚本 `publish_release`，调用者须对该 Lineage 有 `@admin`。脚本 `arguments` 使用 `message`，并在相对代码根目录的 `paths` 与 `all=true` 中二选一。用 `GetScriptRun` 观察 `commit`、`paths`、`push` 和 `health.receipt`，以 receipt 的最终结果确认激活。

已有实例可增加 Dev 部署（第二个 Web 入口），共用其数据库、账号、队列和共享服务。先用 `tfi_dev.py init` 在主检出旁建立 Dev worktree，再把两个 worktree 登记为实例的部署：

```bash
python3 code/scripts/tfi_dev.py init
python3 code/scripts/tfi_development_runtime.py configure --root /实际实例目录 [--dev <Dev worktree>]
python3 code/scripts/tfi_development_runtime.py activate --root /实际实例目录
```

`--dev` 省略时是主检出旁的 `<目录名>-dev`。命令行工具用 `--instance <名称>` 或 `PORTAL_INSTANCE_ROOT` 选择实例。

配置后的发布会排队激活受影响组件（读取返回的 `activation.receipt` 确认结果），Worker 使用平滑换代；无需重建实例，也不
重启数据库和 Provider 账号服务。完整发布范围无需重启时使用 `--no-activate`，随后核对 Release 的实际 HTTP 资源。
静态 URL 的 `portal_v` 由公共 HTTP owner 按文件内容计算 SHA-256；静态发布不依赖 Web 进程换代来更新缓存身份。

内置 Tool 内容在显式发布阶段安装。发布器完成 Release 快进及所请求的推送后、排队激活前，从该完整提交的 Git archive 启动独立解释器，安装声明并回报 `published_content.source.commit`、声明摘要、Tool ID 与版本。未提交的 Dev/Release 文件及发布器已导入的模块不参与声明求值；不自动停止账号服务。

ResourceService 普通启动只负责现行 schema 与服务装配，不更新 Tool 声明。首次安装从完整校验过的 engineering 包源码调用同一 Tool owner；读取、重启或未发布编辑不会注册新 Tool。Tool 内容批次失败时写入和版本审计一起回滚；发布回报保留 `stage=published_content`、已快进/推送的事实，尚不排队激活。修复原因后重试标准发布命令；同提交且内容不变时保留 ID、版本与审计。已退役声明的身份与历史仍保留，用户自建 Tool 的编辑/删除不受同步影响。

首次激活启动已安装的服务；普通发布根据进程实际导入记录重启，不再按历史 ISA、Tool 或权限迁移的文件名执行预检、停写或转换。所属服务在开放业务请求前显式安装现行 schema，Web 请求与普通使用路径不做 DDL。

存量结构维护使用独立的一次性维护入口。先核实属主合同与只读预检，通过统一平台服务控制适配器反序停止全部业务写者，证明完整进程树退出并退役旧数据库连接。需要一起保留的身份原文、JSONB 列转换和依赖对象恢复由同一外层事务提交，后段失败全部回滚；提交结果未知则先重连核实。转换和回读完成后按依赖顺序显式安装并启动新服务，失败不报告成功。PostgreSQL、NATS 与 Provider 账号服务继续运行；完成后的维护代码不进入常规启动与发布路径。

## Resident 从哪里读取规则

仓库根目录 `AGENTS.md` 是开发入口；Resident Folder 的小写 `resident.md` 保存节点身份，
由 Portal 显式注入。公开 `/guide/agent.md` 面向外部 User 客户端。
Portal 托管的 Codex 关闭自动项目文档加载，因此不能只修改 `AGENTS.md` 来向 Resident 传递流程。

共用提示的源码是 `code/core_skills/tfi-agent-rule/`，后台服务运行时直接读取自身代码目录中
`core_skills/tfi-agent-rule/` 的主文件及对应角色文件，实例的 skills 区域不保存副本。`resident`
角色通过其中的开发任务规则读取 `portal-development.md` 和 SPEC；不会自动注入 development 角色全文。
修改随代码发布生效，并通过 `GetPromptInjectionPreview` 检查正文和发送时机。
共用规则要求必读的 `create-skill`、`manage-knowledge-base` 同样以 `code/core_skills/` 为源码，
按同一方式生效。
已送达的会话内容不会因文件变化而被改写；首轮、后续轮次、压缩后发送各按注入设置执行。
