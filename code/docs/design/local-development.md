# Dev / Release 双工作树与快速发布

权威设计为 SPEC 索引中的 [Portal 共享运行基础与 Dev 到 Release 的快速发布流程](../../../instance/example_instance/seed/data/projects/AI员工/knowledge_base/decision/20260924__decision__Portal_共享运行基础与_Dev_到_Release_的发布流程__decision_08bb2d9141f9.md)。旧双实例部署规范 `decision_850e6248d680` 仅作历史记录，不用于配置当前开发站。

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

首次激活，或发布变更以下任一文件时，使用停稳后切换：

- `code/management_portal/hatg/instruction_renames.py`
- `code/management_portal/permission_system/scheme/repository.py`
- `code/management_portal/permission_system/scheme/d066_migration.py`
- `code/management_portal/society_service/instruction_name_migration.py`
- `code/management_portal/society_service/instruction_normalization.py`
- `code/management_portal/society_service/isa_definition_normalization.py`
- `code/management_portal/society_service/isa_contract_migration.py`
- `code/management_portal/society_service/facade_members.py`

该路径选齐受管共享服务、Web、Dev Web、公共网关和已启用或仍在运行的功能服务。先核全部所选 unit 的 `KillMode=control-group`，再按反向顺序停止，包括 Worker；逐项核 `ActiveState` 为 inactive/failed、MainPID/ControlPID 为 0、ControlGroup 为空。不能证明旧进程树退出时阻断，不采用保留旧 turn 的 HUP。PostgreSQL、NATS 和 Provider 账号服务继续运行。

所有旧提交写者停止后，先启动新 Resource，供签名 owner RPC 查询及提交后身份投影使用；Web/网关、Execution、Society、Worker 仍停止。发布器使用 Society 实际代码及实例环境执行 `python -m management_portal.society_service.server --apply-isa-name-migration`，成功后才恢复其余新服务，Resource 不再重复重启。该入口复用原迁移 owner 的只读 check、在途 Effect 阻断、冻结历史保留和明确延期 Lineage 范围；异常不产生成功回执，也不恢复业务服务；Resource 可保持运行供诊断/投影恢复。图提交后的 RPC 失败为 projection.pending/domain_committed，不是图事务回滚；必须先按原投影 owner 恢复精确 revision，不能仅因再次迁移无变更就宣称投影已完成。`--check-isa-name-migration` 仍为独立只读预检，不能代替停写后的检查与迁移。人工执行 apply 的前置条件同样是停稳全部旧写者。

普通 Society 启动不枚举全库做 ISA 迁移，只恢复工作流及启动后台处理；没有跨启动版本标记或缓存。首次激活以及上列合同文件变更执行显式切换；`server.py`、`scripts/tfi_development_runtime.py` 的修改也触发该屏障，包含本次启动入口迁出的发布。普通非合同发布保留 Worker HUP 行为。停止、迁移或健康检查失败均不能报告激活完成。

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
