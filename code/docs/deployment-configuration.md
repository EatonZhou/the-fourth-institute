# 实例配置

一个实例的配置只在实例根目录下的三类文件中（《Portal 实例协议》`decision_d88306d0bd17`）：

| 文件 | 归属 |
| --- | --- |
| `instance.json` | 清单：身份、部署（代码根与网页端口）、网络、服务名前缀与组件、数据绑定的依赖（PostgreSQL、备份程序）及主机工具和磁盘监控位置、区域位置 |
| `site.json` | 站点设置：认证、备份、Provider、Pulse、通知等功能设置，不含路径 |
| `secrets/` | 数据库连接（`postgres.env`）、签名密钥、外部服务凭据、私密代理设置 |

`management_common.instance.manifest` 读取并校验实例清单。`management_common.runtime_configuration` 是进程的唯一配置入口：启动器传递实例选择、组件身份（`PORTAL_PROCESS_COMPONENT`）、Web 部署及构建身份；组件身份用于推导 owner 模式，不是额外功能开关。服务模式、socket、NATS 地址和资源索引 schema 不接受独立环境覆盖。Web 以自己的部署提供指令 socket；共享进程选择清单中的 Dev，否则选择 Release。全部进程的源码仍使用清单指定的完整 Dev 树（独立实例使用 Release 树）。

`configuration()` 延迟装配进程配置；`configure_process()` 在可执行入口和 Society 子进程入口绑定角色。实例路径由清单 owner 按修订刷新，业务读取和权限判断继续使用各自当前事实。已有非秘密运行参数在配置入口有唯一默认值；Society 运行参数统一使用 `PORTAL_SOCIETY_*`，不保留 `PORTAL_LINEAGE_*` 的服务参数别名。Resident 的 `PORTAL_LINEAGE_ID` 是身份协议，保持不变。

隔离测试通过 `RuntimeConfiguration`、`bind_configuration()` 和 `using_configuration()` 显式注入连接、namespace、本地服务和通知端口；Society spawn 子进程显式接收同一配置。生产路径不读取测试 namespace、模式或 socket 环境覆盖。数据库凭据、SMTP 凭据和 RPC 密钥内容仍由实际 secret owner 读取，不进入配置展示；Provider 标准环境、执行身份和脚本输入输出由各自协议 owner 管理。命令行工具仍用 `--instance <名称>` 或 `PORTAL_INSTANCE_ROOT` 选择实例。

创建、端口修改、代码更新和退役由安装器执行，见 [安装器说明](../INSTALL.md)。修改端口时安装器在本机登记锁内确认端口和服务名前缀不与其他已登记实例重复，再替换清单；写清单与生命周期操作共用实例根目录下的 `.configuration.lock`。

`load()` 读取并校验核心配置：身份、部署、核心端口、服务清单结构与存储位置。程序定义和附加监听配置按服务归属校验，`service_code()`、`service_environment()`、`service_program()` 与 `listener()` 在使用选定服务时执行对应检查；一个服务的定义错误不阻断无关页面或其他服务启动。配置写入前使用 `validate()` 校验整个候选清单，拒绝未注册的程序或监听、缺失程序的附加组件、不完整定义、非法路径及端口冲突。实例状态返回按组件归属的 `configuration_errors`，保留核心页面和停服入口。

运行时路径读取通过 `instance_manifest.current_instance()` 复用已校验的核心配置，`portal_paths` 与登记位置解析共用此入口。每次读取核对所选实例及清单文件的身份、修改时间、变更时间与大小，修改、替换、删除或切换实例立即使旧版本失效；清单不能是软链接。此复用只保存配置，文件遍历、资源授权、个人空间边界和正文仍按各自领域的当前事实检查。

## 每日资讯与发行团队

在 `site.json` 的 `deployment.daily_news.editions` 中为每个栏目设置 `title` 和本实例的 `lineage_id`。栏目键供页面选择，配置中的第一项是默认栏目。资讯从所选 Lineage 的报告目录读取。

启动发行任务前，在 `deployment.distribution` 填写本实例的 `facade_resident_id`、`responsible_resident_id` 和 `supervisor_resident_id`。缺少任一角色时，启动入口会列出待配置的键。

## 主机工具和磁盘监控

`instance.json` 的 `dependencies` 登记 `rclone`、`direct_rclone_program`、`colab_cli`、`drive_archive` 和可选的 `disk_resources`。工具可使用区域引用或规范绝对路径。磁盘监控的本机路径和 SSH 配置使用相同的规则，远端磁盘路径按远端主机的路径填写。站点功能开关、Colab 会话名和传输网络路由保留在 `site.json`。


Article 排版依赖属于代码层。运行目标部署的 `scripts/install_article_tooling` 安装 TeX 和 TexLab，安装器把两者分别放在该代码目录的 `dependencies/article/` 下的版本目录中。可用 `scripts/bootstrap_portal doctor article --tools-only` 检查。Dev 与 Release 分别准备其代码目录的依赖。

Portal 移动 Workspace 时处理其 Python 环境中的旧路径。管理员在 Portal 外离线搬迁已有目录后，可运行 `python3 code/scripts/relocate_workspace_venvs.py <旧绝对路径> <新绝对路径>` 修复其中的虚拟环境。

## HDD 根与文件引用

实例在 `dependencies.disk_resources` 中为每个 HDD 根登记一条本地记录，使用唯一的 `hdd_` 前缀 ID 和一个规范绝对根路径。业务登记使用 `hdd_data:相对路径` 或 `hdd_data2:相对路径`。Portal 按当前实例解析。已登记 Workspace 中的内容继续使用 Workspace 资源地址。

Workspace 的 HDD 登记表保存盘 ID 和盘内相对位置。磁盘上的软链使用从链接父目录到解析目标的相对路径。实例搬盘后用 `scripts/update_hdd_link.py <Workspace>/HDD/<入口> hdd_data:<盘内相对路径>` 按登记重新生成链接。Preview 为登录用户提供两块盘顶层 README.md 和 RESOURCE_REGISTER.md 的只读文本预览；其他内容沿用原有资源授权。

使用宿主机托管的 Google Drive 桌面 OAuth 时，在实例清单的 `dependencies.drive_login_config` 登记生产 rclone 配置的位置。此接入使用配置同目录的 `access-token.lock` 与刷新程序互斥。首页仅向该设备的人类管理员显示重新登录步骤。管理员复制命令后在宿主机终端以已有的 sudo 权限执行。

直连部署可登记 `dependencies.direct_drive_quota_launcher` 作为容量采集入口。它须支持无交互 sudo，在物理出口分组中降权到调用者，再读取该用户的托管 remote。采集仅执行 `about colab_drive: --json`。

## Telepus 微信附件的备用上传出口

区分本地写入和上传回执。`completed_bytes` 是本地写入量的下界，即使写满也不能证明上游接收。直连或本机隧道上传的 `write_ms` 统计客户端写入请求的耗时，`response_wait_ms` 统计写完后等待响应头的耗时。若 `phase=response` 且 `http_status=500`，服务已返回错误，此时还没有发送微信文件消息。`cdn_error` 仅是对上游错误头的粗分类，`absent` 表示没有可用提示，`other` 表示无法归类。`timeout` 是上游提示，客户端超时另看 `timed_out`。不要记录签名地址或原始错误头。

微信 CDN 在写入时连续中断或返回 5xx 时，先核对任务的 `upload_diagnostics`。更换 CDN 对端后仍从同一本地地址发出，不能据此判断公网出口是否改变。可由站点管理员提供一个走独立网络的本机 HTTP CONNECT 服务，仅允许访问经批准的微信上传域名的 443 端口，保留端到端 TLS，不解密或记录请求。

将服务绑定到 `127.0.0.1`，把监听端口作为整数写入 `site.json` 的 `deployment.telepus.weixin_upload_retry_port`，按站点流程加载配置。此值默认留空。用户按编号重投已失败的附件时，第一次上传就优先选择备用出口。其他情况下，主机上传发生传输故障且下一次仍使用同类入口时才选择它。已有 HTTPS 代理优先。扫码、取凭据、微信消息和其他渠道不使用这个端口。撤回配置时删除该键并重新加载。

请确认备用服务确实走独立的授权线路，仅放行获准的微信 CDN 域名的 443 端口。使用测试绑定和自制附件检查上传记录的 `route=retry_proxy`、上传回执、文件消息回执和接收端文件校验值。没有独立线路时可先修复主机出口。若按编号重投时同一出口跨节点连续低速写入并收到 HTTP 500，且没有其他可选入口，系统会提前停止本轮自动重试并保留编号。

用授权测试收件端和自制附件验收。检查任务的失败记录和 `upload_success.route` 是否出现 `retry_proxy`，再对照微信消息 ID、收件端实收文件和原文件摘要。失败通知 ID 和登录下载链接不代表微信附件送达。

## 附加服务注册

附加服务通过安装器的 `register-service` 入口登记，见 [安装器说明](../INSTALL.md)。服务组件、完整程序定义与可选监听在实例配置锁和主机登记锁内一起校验、一次原子替换，不能分别手工写入 `components` 和 `programs`。Provider 账号服务使用同一注册与服务定义安装入口，内置启动器目录由代码统一持有，不重复登记程序。

程序对象包含 `entrypoint`、`arguments` 和 `working_directory`；实例区域内的位置必须使用区域引用，其他位置使用规范绝对路径。`--listener` 可提供包含 `bind`、`port` 的 JSON 文件；`--listener-bind` 则在指定 IP 上分配一个可用端口。二者只能选一个，监听与程序一并提交。注册后只安装选定服务的单元，不启动或重启其他服务；原生单元安装失败可以重试，已提交的清单始终保持完整。

## Linux 服务账号

实例的服务默认继承已批准的 Linux 用户管理器身份。新装从安装器的非 root 运行身份绑定账号；已有实例由管理员核对实际身份后用 `configure-services --settings <JSON>` 登记。清单中的 `services.linux_accounts` 由 `default` 和 `host_units` 组成。原生用户单元的 unit、用途和访问范围从组件清单、程序定义、实例区域和凭据引用取得，负责人和默认选择根据 `default` 记录。用户单元不得覆盖 `User`、`Group`、`SupplementaryGroups` 或启用 `DynamicUser`。

- `default` 登记 `account`、`uid`、`gid`、`origin`、`creation_ref`、`owner` 和 `approval_ref`。新装的默认引用记录以现有账号安装实例的选择，账号来源证据不足时记为 `unknown`。
- `host_units` 按系统 unit 全名登记。每项需要 `kind`、`purpose`、`owner`、`approval_ref`、`creation_ref`、`origin`、`config_sha256`、`access` 和 `retirement_ref`。持久身份额外记录 `account`、`uid` 和 `gid`；动态身份按 unit 和配置摘要标识，运行时 UID 可回收。模板审批覆盖同版本模板，实际落地的具体 unit 一并登记，无须逐次审批 UID。
- `origin` 取 `portal`、`distribution`、`manual` 或 `unknown`，按包归属、创建回执或部署记录核实。NSS 或 `/etc/passwd` 可见身份总数只能用于主机盘点。`access` 分列 `paths`、`credentials`、`supplementary_groups`、`sockets` 和 `state_directories`，每项为作用范围说明的字符串列表，无需访问时写空列表。只登记路径、模式和凭据用途，凭据内容仍留在原授权边界内。`config_sha256` 对生效的 fragment 及 systemd 所列顺序的 drop-ins 计算摘要，每份先加入其字节长度的八字节大端无符号整数，再加入原始字节。

系统单元由获授权的主机维护者操作。服务负责人提交复用不足、权限范围、可验证的隔离收益和退役计划，实例管理员批准后实施并登记。有效配置、已运行进程和权限链应分别验证，尤其是继承进入进程的补充组、socket ACL、目录所有权、凭据可读性和 systemd 动态状态目录。服务重启后复核；定期审计使用 `python3 code/scripts/tfi_release_install.py audit-linux-accounts --instance <名称>`。命令核对受管定义及账号、系统单元配置摘要和有效身份，呈现待维护者核实的权限范围。对模板、实时 ACL、动态目录和 root 持有的凭据，由维护者在主机上比对，记录审计时间、结果和审批引用。

改写或退役系统单元前先核对调用方和在途工作，保留可恢复的定义与授权差异。切换后以实际进程身份、授权链路、重启和回退验证为验收依据。只清理已确认专属的授权、动态状态和身份；共享账号、发行版账号及创建归属未知的账号须保留。限制 root 登录和凭据的服务须维持独立边界，普通工作进程使用获批用户。

## Home 汇报的可选媒体依赖

文字汇报不依赖媒体工具。Portal视频编码使用FFmpeg（libx264；合成已有音轨时使用AAC）和CJK字体。报告自带的动画为无配音字幕视频；解释页接受固定音轨文件，按媒体合同合成视频。

可使用主机已安装的编码器和字体，或导入与目标平台匹配的已验证离线包：

```sh
python3 code/management_portal/features/home_report/dependencies.py --code code \
  --bundle /path/to/home-report-media.tar.gz --sha256 <交付的完整摘要>
```

命令核对包摘要与逐文件清单，再安装到`dependencies/native/home-report-media-v2/`。构建器只打包视频编码器和字体；目标平台要求见包内清单。Dev与Release的代码旁分别准备，版本不同的包不能原位覆盖。该命令不安装系统包，不改实例配置或重启。

需要自定义工具或字体位置时，进程可显式设置`TFI_HOME_REPORT_FFMPEG`、`TFI_HOME_REPORT_FONT`；默认字体为Noto Sans CJK。视频生成失败独立显示并支持重试，不能将文字汇报可用或依赖安装完成当作播放验收。

## 设备 SSH 本机路径

设备连接用的 SSH 配置文件（`config_path`）和私钥文件引用（`identity_file`）保存在设备登记的 `access_methods.ssh` 中，站点设置不含这类路径。值必须是主机上文件的规范绝对路径（不含 `..`），这些文件属于主机，不随实例备份、搬迁或退役；登记中只保存路径，不保存私钥或密码。

修改入口是 `UpdateResource` 对设备的 `access_methods` 修改（设备登记的 `update_device`）。主机、账号和端口同在这份登记中。GPU 子设备沿父链找到实际 SSH 入口后，使用该入口设备的登记。设备连接测试、终端和 GPU 状态采集共用设备后端的同一份读取，每次读取当前登记。路径不是绝对路径时返回配置错误。

## Provider 程序入口

Provider 程序属于代码层，安装在实例所运行代码旁的 `dependencies/providers/` 中，由 `management_common.code_environment.provider_entry` 定位，不写在清单或站点设置里：

| 入口 | 用途 |
| --- | --- |
| `codex`（Windows 为 `codex-cli-current`） | 所有 Codex 账号共用的程序入口 |
| `claude-agent-sdk-current` | 旧版 Claude 安装的 SDK 入口，供迁移复用 |
| `claude-app-server-current` | Claude provider 整包入口。版本格式为 Claude Code 官方 CLI 版本加 `-修订号`。每个包固定 Portal 适配代码、SDK 目录和随 SDK 分发的 Claude Code CLI，更新和回退共用此入口。同一 CLI 下升级 SDK 或修改 Portal 适配代码时递增 `PROVIDER_REVISION`。包内 `COMPONENTS.json` 记录 SDK 及实际 CLI 版本。 |
| `kimi-code-current` | Kimi Code 程序包入口 |
| `dsh-runtime-current` | DSH 依赖与桥接运行时入口 |
| `opencode-current` | OpenCode 程序包入口 |
| `antigravity-current` | Antigravity 程序包入口 |

Provider 管理页和更新结果均使用整包版本。Codex、Antigravity、OpenCode 和原版 Kimi 使用官方后台版本，Kimi 的 2.4.1 权限补丁版为 `2.4.1-1`。DSH 与 dsh-llm 同版时显示 DSH 官方号，异版组合按安装时分配的 `-1`、`-2` 等修订号区分，修订号保存在版本包中，回退时沿用原号。

入口保留最后一级软链接；服务定义引用入口而不是某个版本。启动方和更新器使用同一入口。候选就绪后，更新器订阅当前 Provider 的执行释放事件。所有账号的在途任务结束后，更新器取得 PostgreSQL 切换锁，再核对候选和忙闲状态。此时新 Worker 等待切换完成后领取任务。Kimi 同时核对原生回合。候选等待期间每五分钟从本地记录补查一次；Execution 服务启动时会检查是否需要恢复待切换作业。更新失败回退原入口和同一组服务。不在主机 PATH 中查找 Provider 程序。更新器重试切换时启动的瞬态作业 `<前缀>-provider-activation` 属于实例：停止实例时一并停止，停止前核对它是瞬态单元且环境选择的是本实例。

Codex 各账号的主机目录保存凭据和会话，共用 `codex_binary`；socket 和 Portal 控制文件保存在实例 runtime。账号下由 Codex 自身生成的 `packages/app-server-daemon` 属于独立的自管理安装产物，不能充当 Portal 程序入口；清理前须检查运行进程和实际服务命令是否引用它。

## 执行账号目录

订阅账号的主机目录由登记的 `config.account_dir` 持有，必须显式提供规范绝对路径，不能经过软链接。目录的位置由主机用户选择，Portal 不设默认目录。

指定目录不存在时创建空目录后登录；接入现有账号直接登记其路径。Portal 不复制凭据，不移动或改名目录，删除登记保留 Provider 数据。运行时必须使用登记路径，缺失目录或登记路径时直接报错。更改目录需要账号无绑定会话、执行或登录，随后按新登记重建常驻进程。

每个 Codex 服务通过 `--account-id` 指定账号，启动入口从正式账号登记解析并校验 `CODEX_HOME`。实例 runtime 可以清理重建，账号目录始终从登记取得。Kimi 按账号使用实例 runtime 下的控制目录。每个实例运行自己的常驻进程，多个实例与终端 CLI 共享同一目录里的登录与会话，由 Provider 自己协调登录刷新。进程控制记录、socket 和 Windows Job 身份归各实例所有。索引备份、启动锁、作业状态与日志保存在实例 runtime。

设备详情读取 `site.json` 中的 `deployment.device_kind_skills` 对象。键是登记的 `device_kind`，值是本实例技能目录中的技能名称。配置了名称的设备显示技能搜索链接；缺少映射或名称为空时省略链接。技能目录按当前读者权限返回结果。
