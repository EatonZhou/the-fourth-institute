# TFI 发行后端

`/api/workbenches/release` 是登录后的发布业务接口。POST 参数为
`{id, panel:"packaging", operation, arguments}`。HTTP 层保留会话和 CSRF
保护；此领域不要求发布权限，也不向普通资源或工作台操作授予权限。

查询支持 `configs.list/get`、`runs.list/get`、`targets` 和 `candidates`。
配置经 SaveReleaseConfiguration 保存。客户端生成配置 ID，并在发起保存前持久化该 ID 和本次请求的幂等键。编辑沿用配置 ID，另存为生成新 ID。回执保留配置 ID 和名称，完整内容由 configs.get 读取。
`StartReleaseRun` 接受 `request_key`、`mode:publish|full_test`、`snapshot` 或 `config_id`、
独立的 `tau_validation` 和 `provenance`。服务生成 ID，运行快照不可变。
同次请求重试返回同一 ID，主动再次运行换键。`snapshot` 是选择范围的权威，
不依赖另传的一份自然语言任务文本。

发行物从仓库的 `core_skills/` 导出核心执行规则、统一 ID 工具及任务 Skill。研究地图、项目创建、定时工作和资源类型维护均从这个目录读取。导出清单由 `core_skills.py` 定义，必需文件缺失时生成失败。显式 `source_root` 只替换导出来源的根目录。安装后核心 Skill 随代码更新，共享 Skill 区域可以为空。

`candidates/release_features` 的 `resolution.resource_dependencies` 是类型到页面、
发布投影、普通 Lineage 和所属 Project 的唯一依赖解析结果（schema
`tfi.release-resource-dependencies`）。它从资源 provider 所有权、原生
`resource_chat` target 和功能声明的 Workbench 已发布绑定读取关系，不创建绑定。
`type_reasons` 与 `edges` 保留直接选型、SPEC/IMPROVE 条目及共享依赖的原因；
`projections` 固定发布 revision 和 alias→Lineage，`lineages/projects` 按 ID 去重。
缺失类型、目标或发布绑定记入 `gaps`，阻止生成可安装工程，但允许保存待配置清单。

新配置保存/另存会重算并保存 `snapshot.resource_dependencies`，按配置 ID 发起的新
运行沿用当前保存内容中的关系；直接提交快照时由服务端重算。生成时验证固定版本及
绑定仍存在并保持一致；绑定变化要求重新保存/创建请求，不静默替换已有运行。
manifest 同时记录这份解析结果。自动 Lineage 只带成员结构和基础 Workspace，历史、
输出目录、额外绑定和默认启用不自动选择；显式手选的选项保持原值。移除某类型后，
仍被其它类型、文档或手选范围要求的关系保留；不因依赖页面而复制全部业务实例。
存量运行在停写窗口转换。转换保留依赖范围和受理时的快照摘要，重放时用该摘要核对原生成物。

`targets` 操作返回唯一目标目录及给定快照的组合解析。新配置/运行保存
`target_platforms`；缺省目标为 Linux。`management_common.distribution.targets` 统一 OS/架构
识别、能力矩阵和无副作用前检。实现状态与实机验证分列；有能力缺口的选择
可保存，生成时进入 `needs_configuration`。安装器消费工程声明的目标、架构和
依赖约束，再自行探测实际二进制与依赖。Windows/macOS 当前为 incomplete/not_run。
`candidates` 下的 `release_targets` 是同一目录的兼容入口；每个 target 包含
`gaps`。未知但格式合法的目标 ID 保留在配置中，解析为 unsupported，阻止生成。
候选结果中的数据库时间统一递归转换为 UTC ISO 字符串，包括模板和权限方案。

发布面板的 `native` / `detail` 请求增加 `panel=packaging`，返回当前已发布
development 工作台的发布面板及 `release_scope=packaging`。同面板的 `state`
使用独立、按登录 actor 隔离的偏好，限制 480KB。资产走
`/api/workbenches/release-assets/<id>/<revision>/<hash>/<file>`；只接受当前
已发布修订的 packaging HTML 和非 HTML 依赖。普通工作台和未发布版本仍走
原有授权。发布面板不装载普通 Resident 对话，运行提交由单一发布服务负责。
页面按当前 actor 读取发行偏好。离线转换只更新草稿清单，保留已提交请求的原文、请求键和消息 ID。

运行持久化位于 `distribution` 领域。请求通过既有 Resident input scope
和确定性消息 ID 投递给 Family 门面。内部生成、安装及监督调用 `ReleaseStore.report`
写入 CAS 阶段记录；浏览器没有伪造阶段或成功状态的接口。

生成入口：

```sh
.venv/bin/python scripts/generate_tfi_distribution.py show --run-id RUN_ID --environment SOURCE_ENV_FILE
.venv/bin/python scripts/generate_tfi_distribution.py generate --run-id RUN_ID --environment SOURCE_ENV_FILE
```

非空自然语言范围要求 Resident 提交绑定 `snapshot_sha256` 的 `--resolution`
文件。确定性解析不会根据知识链接自动扩大实例选择。生成目录为配置目的根下的
run ID；已有成功工程不会被重写，也不修改源库、源文件或公开推送。
失败重试用 `--attempt 2` 等生成兄弟目录，保留旧工程及失败证据。阶段记录包含
新 manifest SHA256；同一已生成 attempt 的回执重试不重写产物，也不覆盖后续安装失败。

manifest 使用 `tfi.release-engineering`。代码、PostgreSQL SQL、数据区域目录
和安装入口均为工程相对路径；`inventory` 只排除工程根 manifest 本身，
包含嵌套同名文件。

实例文件按区域存放：工程里的 `data/<区域>/<相对路径>` 安装时复制到新实例同名区域
（`manifest.files` 列出本工程提供的区域，值固定为 `data/<区域>`，区域名取自实例协议的
区域，不含 `provider-state`；没有内容的区域不出现）。记录和生成文本用同一个位置的区域写法
`<区域>:<相对路径>`，复制前后指向同一个文件；只有 `${code_root}` 仍是安装器替换的占位符
（`directory_mappings`）。各类内容的位置：

- Project：`projects:<项目>/…`；Project 的知识条目 `projects:<项目>/knowledge_base/<类型>/<文件>`。
- Repo 和 Article 分别放入 `projects:<项目>/codes/<repo_id>` 和
  `projects:<项目>/articles/<article_id>`。仓库、文章和项目知识文件仅在归属唯一时自动定位。
  没有归属或归属多个项目时，导出者须在 resolution 的 `file_locations`
  （`{资源ID: "区域:相对路径"}`）中指定位置。此位置只决定副本放置，不改变原有项目关联。
  额外绑定的 Workspace 同样用 `file_locations` 指定。
- Lineage 目录：属于项目的放在 `projects:<项目>/agents/<lineage_id>`，其余放在
  `lineages:<lineage_id>`；Resident 自己的 Workspace 在其下的 `residents/<resident_id>/workspace`。
- Skill 包位于 `skills:<skill_id>`，项目单篇 Skill 沿用知识文件布局。Paper 包位于 `papers:items/selected/<paper_id>`。
- 工作台冻结的 Workspace 文件（只导出声明过的文件）：`features:projection_evidence/<workspace_id>/…`。
- 工作台应用构建产物：`features:projection_applications/<内容哈希>/`。

记录 Git 基线和代码树摘要，具体文件内容由 inventory 固定。
工程不含密钥目录，订阅账号在目标主机登记，源认证信息留在源实例。
Repo 从注册的 canonical_checkout 复制代码，Paper 从注册 manifest 所在目录
复制 PDF 与附件；找不到这些实际内容时进入未解析状态，不静默省略。
发行 Repo 保留原 ID/schema，以 `source_kind=exported_tree` 声明不带 `.git` 的源码树。
投影代码 Repo 绑定 `${code_root}`，其他复制的 Repo 绑定 `projects:<项目>/codes/<id>`；
checkouts 只保留该根，清空远端和 SSH 路径并关闭 push。运行时按显式根判断存活，
允许原生文件读取，拒绝 Git 历史及写操作；不从源站 checkout 或远端回退。

工程只用于创建新实例，不声明升级。已有实例按《Portal 实例协议》「代码更新」
切换代码。升级已有发行数据时，按下列维护顺序在切换前完成转换。
代码修复（`rebuild_code_run`）为未完成的运行用新代码重建工程，复用同一次导出的
已冻结数据与数据库，数据字节变化即拒绝。

历史导出保留聊天、执行、序列及载荷。消费队列、旧 session 绑定、恢复工作
在副本清空，活动输入和触发路径取消，事件源暂停。原控制行匿名化归档到
`distribution_history.records`；`history_freeze` 记录处理范围。安装器导入后、
启动服务前只读核查无活动输入/队列/触发路径（有监督 Resident 的工程用其核查证据）。新实例
默认不运行 Lineage 定时源，须单独配置。冻结核查完成后，安装初始化一次性恢复
普通 Lineage 的非定时事件源，使门面新收到的请求能够触发 Router。
观察源通过原生恢复操作重建基线，不重放导出前的状态变化。Portal System 与
显式功能开关管理的事件源继续遵守对应功能默认值；定时源保持暂停。
该恢复只接受精确的发行冻结检查点 `{"paused":true}` 及原生启动规范化产生的
同一空状态。恢复后由安装指令保存已恢复的入口和证据。维护脚本将旧账本的两种恢复范围分别转换为 selected_lineage_events 与 ordinary_lineage_events。再次安装时按已有回执保留本地暂停状态。
重试和代码更新不会覆盖本站已经设置的暂停或游标。存量实例可在停止应用后使用
安装器 `repair-lineage-events --instance <名称> --seed-manifest <原始seed manifest>`
进行同一次性恢复；命令核对实例的 `seed_version`，临时只启动独立 PostgreSQL，
不导入 seed SQL、不运行历史任务、不启动应用服务。
生成前按实际 PostgreSQL 约束扫描全部外键。只有领域明确允许且实际可空的
源 Provider Session 控制引用被分离；执行和消息历史保留，原引用归档。
匿名化导致最近活动投影同键时按其 owner 语义保留最新时间，不去重消息载荷。

完整测试运行固定监督 Resident，成功报告必须包含 manifest、检查通过、
实例 URL 和行为证据。请求 TAU 时保存统一格式的 `tau_report` 使用报告，由负责 Resident 结合实际安装和使用情况判断完整发行测试的结果。报告中的流程进展和问题清单不自动决定整个发行测试的成败；缺少截图、计时或因果材料注明未记录。接口只检查报告结构。
工程生成、安装健康和模型行为验收分别记录，任何一个阶段都不代替完整验收。

## 功能带出与安装默认状态（v53）

新配置的 `feature_states={id:{included:boolean|null,default_enabled:boolean|null}}`
是唯一功能状态来源；保存、另存与新 run 都保留同一结构。独立安装从发布配置读取默认状态，同一安装的重复执行由安装指令回执识别。数据升级先运行发行状态维护脚本。快照转换保留原始选择摘要用于校验旧生成物，发布请求仍按受理时的输入摘要去重。

`candidates` 的 `release_features` 接受 `{snapshot}`，返回
`{schema,features:[{id,title,initial_default,default_source,adapter,code_requires,
runtime_requires,system_flow_ids,...}],resolution}`。System 候选来自同一只读源快照
的真实 Function Block 与独立事件源；流程 ID 为 `flow:<真实ID>`。计时
工作流按原生 client_key 合并到设置的 feature ID，不能出现第二份启停状态。

manifest 与副本 `config/distribution.json` 保留 `feature_resolution`，其中
states 分别记录手动带出、代码依赖带出、默认意图、解析来源、实际有效状态和
本站缺少条件；conflicts 阻止生成。代码依赖自动带出；运行依赖被显式关闭时
报冲突。有代码但不存在原生启停映射的能力，其“默认关闭”明确阻止生成，
不能只写 manifest 却声称已生效。默认开启且缺模型、账号、目标或服务单元时
保留意图，标 needs_configuration。普通事件流程默认值未设置时须明确选择。

安装器在冻结只读核查之后、服务启动之前调用
`distribution.initialization.initialize(manifest, target_connection, instance,
site_config_path=<实例根>/site.json)`。
connection 必须是安装器连接新实例数据库的 psycopg 连接，instance 为新实例的清单；
有 System 设置绑定时必须传目标 site_config_path。helper 使用原生执行设置、
应用接单开关和事件源暂停状态，不启动服务或业务工作。
组件恢复调用原生 resume 基线逻辑，不恢复旧队列、租约、session 或历史 checkpoint。
初始化 ledger 保证同一数据库上的重试保留已应用的选择。创建失败的实例由安装器
保留失败记录，退役后重新创建，不做半完成初始化的重放或回滚。

初始化结果的 `lineage_timer_required` 缺省 false；仅有效开启、依赖就绪、
初始化成功且目标 checkpoint 未暂停的原生 `time.reached` 事件源可使其为 true。
`lineage_timer_sources` 给出 feature_id/lineage_id/source_id 证据；重试重新读取
目标暂停状态，不把缺失 progress 当作已开启。保存、打包和 helper 都不调度工作。

计时 与核心执行代码共用模块，生成器在副本中单独关闭未带出功能的
原生初始值及读写入口，不能由核心默认 TRUE 或残留设置行重新启用。已带出功能
继续使用原生设置和安装初始化，保留默认关闭后的本站启用入口；源模块不改写。

发行依赖约束文件、摘要、来源选择规则及非完整锁定限制记录在
`dependency_materials`；实际安装版本/二进制摘要由安装器另记。根 INSTALL.md
采用固定安装器的完整说明。旧 attempt 不因这些新增字段重新写入。

资源类型裁剪后，生成器按副本原生 vocabulary 投影全部内置权限方案：each
只留已安装类型，无类型的规则及其授权移除，不降成分类节点、不重新挂靠。
保留规则丢失父级/回退依赖时拒绝生成；保留的管理员授权不扩权。
独立进程加载副本注册表和指令目录，由原生 Schemes 编译全部内置方案，结果
写入 manifest.permission_validation。此检查不代替真实首管理员注册监督。

已验数据需要固定而源码需修复时，内部生成入口可显式传 `--data-manifest`
和 `--data-manifest-sha256`、新的 `--attempt`。先验证原包全清单及本 run 的
不可变 snapshot，再复用原 SQL/实际资源；新包再核数据逐字节不变，来源分别
记录新代码 commit 与 data_origin 原包摘要。此模式不重新读取活动源数据库，
不覆盖旧包，也不继承之前的安装/功能成功结论。

## 已有发行数据的升级

以下入口位于仓库的 `code/scripts/`。在目标库的隔离副本上演练，并使用集成窗口选定的 PostgreSQL service。每个实例使用自己的数据库角色。配置了数据库命名空间的实例对状态转换命令传入 `--namespace NAME`，审计命令传入实际物理 schema 名。

1. 运行 `audit_release_type_tags.py --service TARGET --schema SCHEMA` 盘点结构化旧标记。可重复传入 `--schema` 或 `--file PATH`。
2. 停止目标实例写入后，运行 `migrate_release_state.py --service TARGET` 查看转换计数。默认一次事务内运行两轮并回滚。加 `--apply` 提交，再运行预演应无变更。独立安装目标的安装回执按其实际数据库单独转换。
3. 对属于应用的可变清单逐个运行 `migrate_release_manifest.py PATH` 预演，再加 `--apply` 原子替换。对于已封存且有摘要引用的产物，使用原件重放，从已核实的选择生成新包。
4. 使用与盘点相同的参数和 `--expect-clear` 复核。核对原请求返回的运行 ID、原包快照摘要、首次安装及再次安装后的本地开关。
