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

内置发布内容在显式发布阶段安装。发布器完成 Release 快进及所请求的推送后、排队激活前，从该完整提交的 Git archive 启动独立解释器，依次安装权限方案、Tool 和 Society 模板。三类声明和各自安装代码来自同一源码快照；不使用发布器已导入的模块、未提交工作树或另一份目录里的声明。回执 `published_content` 记录 source、各 owner 的结果和最终状态；源码真实性由发布/安装器负责，领域保存发布内容及自己的身份/合并合同。

每个 owner 独立事务提交；后续 owner 失败不会伪称前面的提交已回滚。失败回执列出已经完成的 owners、failed_owner 和失败阶段，保留已快进/推送事实，尚不排队激活。修复原因后重试标准发布命令；已经完成且内容不变的 owner 保持幂等。旧提交不能在 Release HEAD 已前进后回写内容。新实例从完整清单校验过的 engineering 包安装同一发布内容，再应用 feature defaults、完成导入对象初始化并启动业务服务。

普通启动和读取不从当前磁盘同步 Tool 或模板。Tool 退休身份与版本审计保留，自建工具的编辑/删除不被改写。模板保存独立发布恢复原文与安装账本，发布保留本地编辑与删除，显式恢复读取已保存原文；发行导出保留账本及恢复来源，包括已经撤出的声明。权限保存方案原文和同源判定槽，进程加载一份固定发布快照；启动来源跟随和三路合并仍按既有合同保留用户编辑、删除和凭证。运行中未发布/不一致的判定槽不能沿旧规则取得授权。

权限 builtin JSON 单独变化也会使已加载方案仓库的组件重新加载，沿用现有按真实模块消费者选择的激活机制；无关数据文件不触发。此类发布不能用 `--no-activate` 宣称运行规则已更新。账号服务政策不变；不添加停写门禁、读时 DDL 或维护型 runtime hook。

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
