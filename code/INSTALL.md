# 安装器：创建、运行、代码更新与退役

实例的生命周期由安装器 `code/scripts/tfi_release_install.py`（入口 `code/scripts/install_tfi_release`）执行，规则见《Portal 实例协议》（`decision_d88306d0bd17`）。命令行、桌面启动器和管理界面调用的是同一套操作。

## 实例在哪里

- **代码目录**：仓库或安装包的程序目录，只放代码、示例实例的发布内容（`instance/example_instance/seed/`）和代码旁的依赖（`dependencies/`）。
- **实例根目录**：默认在代码目录之外的操作系统用户数据目录：Linux `~/.local/share/tfi/instances/<名称>`，macOS `~/Library/Application Support/TFI/instances/<名称>`，Windows `%LOCALAPPDATA%\TFI\instances\<名称>`。可以用 `--root` 指定其他位置（例如服务器上的专用数据目录 `<目录>/<名称>`）；落在代码目录内的位置一律拒绝。
- **本机实例登记**：`~/.config/tfi/instances.json` 只记录名称与实例根目录。安装器、管理界面和命令行都从这里查找实例。

实例根目录下：

```text
instance.json   清单：身份、部署、网络、服务、数据绑定的依赖、区域位置
site.json       站点设置（功能设置，不含路径）
secrets/        数据库连接、签名密钥等
database/       PostgreSQL 集群
data/<区域>/     各区域的默认位置
cache/ runtime/ 可重建的缓存与运行文件
```

清单中没有 Python 路径。服务按所运行代码目录的依赖清单，在代码旁 `dependencies/<依赖摘要>/venv` 找到运行环境；找不到就报错。

## 创建实例

先在仓库根目录组装安装工程（校验示例实例的发布内容，不修改任何数据库）：

```bash
python3 prepare_install.py
```

然后用 Python 3.12 创建实例（默认创建后立即启动）：

```bash
python3 code/scripts/tfi_release_install.py create \
  --engineering .build/example_instance/engineering/manifest.json --name my_portal
```

安装器依次：

1. 校验工程（文件清单、摘要、`data/<区域>/` 布局）和目标平台；用 `--skip-file-verification` 可跳过逐文件摘要，只核对布局与身份。
2. 选择实例根目录、端口（`--web-port`、`--postgres-port`、`--nats-port`，未指定的取本机空闲且不与其他已登记实例重复的端口）和服务名前缀 `tfi-<名称>`；确认清单完整，端口和前缀不与本机其他实例冲突。`--bind 0.0.0.0` 允许局域网访问。
3. 在代码旁准备核心 Python 环境和 PostgreSQL、NATS、Node.js（`--python` 指定创建环境的基础 Python；`--offline` 只用安装包内置的依赖；`--postgres <目录>` 使用已有的 PostgreSQL）。
4. 写入 `instance.json`、`site.json`、`secrets/postgres.env`，登记到本机实例登记。
5. 把示例实例的 `data/<区域>/` 复制到新实例对应区域，初始化数据库并导入示例数据，安装服务单元（Linux systemd 用户单元、macOS launchd、Windows 用户态监督器）。
6. 核查导入的历史已冻结（有监督 Resident 的工程须用 `--freeze-evidence <核查JSON>` 提供该 Resident 的核查结果，须含本次 `run_id`、`supervisor_resident_id`、`manifest_sha256`、`passed:true`，`violations` 均为 0），应用工程声明的功能默认值，再启动服务并检查健康。`--no-start` 只创建不启动。

创建中途失败时，实例保留在登记中并带有未完成记录（`runtime/creation.json`，含失败阶段与原因），不能启动；查看原因后用 `retire` 退役，再重新创建。

新实例用首次管理员初始化建立第一个账号，邀请链接写入实例的 `secrets/first-admin-link.txt`，不输出到终端：

```bash
python3 code/scripts/tfi_release_install.py first-admin --instance my_portal --username yourname
```

`plan` 接受与 `create` 相同的参数，只校验并输出将要写入的清单，不改动主机。

### 演示文稿预览

PPT 和 PPTX 预览需要在 Portal 所在主机上安装 LibreOffice。macOS 可直接将
`LibreOffice.app` 安装到 `/Applications` 或 Portal 服务账号的 `~/Applications`。
Portal 也支持通过服务的 `PATH` 或 `PORTAL_LIBREOFFICE` 指定转换程序。

## 日常操作

```bash
python3 code/scripts/tfi_release_install.py list
python3 code/scripts/tfi_release_install.py status --instance my_portal
python3 code/scripts/tfi_release_install.py stop   --instance my_portal
python3 code/scripts/tfi_release_install.py start  --instance my_portal
```

只启停清单中列出的服务；停止时保留全部数据。两个实例可以同时运行，各用自己的端口。不给 `--instance` 时使用环境变量 `PORTAL_INSTANCE_ROOT` 选择的实例。

修改端口须先停止实例；安装器重新检查与本机其他实例不冲突后更新清单（PostgreSQL 端口同时更新 `secrets/postgres.env`）：

```bash
python3 code/scripts/tfi_release_install.py configure-ports --instance my_portal --release-port 28300
```

### 注册附加服务

将完整程序定义保存为 JSON，例如 `service-program.json`：

```json
{
  "entrypoint": "lineages:example/script/main.py",
  "arguments": ["serve"],
  "working_directory": "lineages:example/script"
}
```

```bash
python3 code/scripts/tfi_release_install.py register-service --instance my_portal \
  --component example-worker --program service-program.json
```

需要监听时，加 `--listener <JSON文件>` 提供 `bind` 和 `port`，或加
`--listener-bind 127.0.0.1` 分配端口。组件、程序和监听在一次配置事务中提交；
缺失程序、非法定义或端口冲突会拒绝整个修改。不要分别编辑在线清单中的组件和程序。
命令只安装该服务的单元，原生安装失败时可重试；启动和重启继续由服务生命周期入口负责。
服务定义错误按组件显示在实例状态的 `configuration_errors` 中，无关页面继续使用核心配置。

## 代码更新

实例没有单独的“升级”操作。代码按开发流程或安装包更新后，运行：

```bash
python3 code/scripts/tfi_release_install.py update-code --instance my_portal
```

它为实例各部署的代码准备依赖（已有则复用），按当前代码刷新服务单元，再重启服务。服务启动时自己把数据库结构更新到新代码需要的样子；示例实例的发布内容不会重新导入。需要退路时，更新前用备份软件做一次备份。

### 修复旧发行实例中暂停的团队入口

旧发行安装可能将普通 Lineage 的全部事件源留在发行冻结状态，表现为门面收到
消息后一直“正在选择成员”，Router 没有开始工作。新安装会自动恢复普通团队的
非定时事件入口。已有实例在更新代码后，用创建该实例时的原始 seed manifest
执行一次修复（先按上述备份建议备份）：

```bash
python3 code/scripts/tfi_release_install.py stop --instance my_portal
python3 code/scripts/tfi_release_install.py repair-lineage-events --instance my_portal \
  --seed-manifest instance/example_instance/seed/manifest.json
python3 code/scripts/tfi_release_install.py start --instance my_portal
```

manifest 的 run ID 必须匹配本站 `instance.json` 的 `seed_version`，使用自定义
发行工程时改用创建时的原始 manifest。命令只临时启动本站 PostgreSQL，不重导
数据库、不修改账号和对话。仅恢复仍为 `{"paused":true}` 或经本站启动规范化后的
同一空冻结状态的普通非定时源，并登记一次性账本。上一版命令恢复零项却登记
完成的实例，在更新代码后也应重新执行；新版补齐漏项，并保留旧版已恢复的入口。
带本地状态、游标或暂停时间的组件不改动。System、功能开关管理的
流程和定时源保留既有设置。再次执行不会撤销使用者后续主动暂停的选择。
旧的等待请求不会因修复自动重放；启动后重新发送请求验证 Router 和成员执行。

## 搬迁实例根目录

同一文件系统内搬迁须先停止实例。目标为尚不存在的规范绝对路径：

```bash
python3 code/scripts/tfi_release_install.py stop --instance my_portal
python3 code/scripts/tfi_release_install.py relocate --instance my_portal --target /new/location/my_portal
python3 code/scripts/tfi_release_install.py start --instance my_portal
```

安装器保留实例身份、端口、服务前缀和数据库；随根目录移动内部区域，外置区域和主机账号目录保持原位。它更新本机登记、服务单元、数据库连接位置和当前数据库路径引用（包括 Model API 的密钥文件），复用 Provider 会话搬迁逻辑，清理旧运行文件与缓存。迁移期间只临时启动 PostgreSQL，完成后仍保持整个实例停止。

操作互斥在搬迁全过程有效。Windows 使用按操作系统用户、实例身份及操作种类命名的跨登录会话互斥量，进程退出自动释放，不在待搬迁目录里持有会阻止改名的文件句柄；Linux/macOS 使用随目录一起移动的锁文件。

迁移引用或会话时失败，实例留在新位置，`runtime/instance-relocation.json` 记录未完成状态并阻止启动；修复原因后对同一新位置再次执行 `relocate`。开始改动前的验证失败不会移动数据；主机登记提交失败会恢复原根目录。跨文件系统或换主机用数据库备份恢复，不能直接复制正在运行的 PostgreSQL 数据目录。备份顺序为先 `pg_dump`，再复制各区域、`secrets/`、清单和站点设置；不复制 `runtime/`、`cache/` 或主机账号目录。

## 退役

```bash
python3 code/scripts/tfi_release_install.py retire --instance my_portal
```

停止服务、删除服务单元、从本机实例登记注销、删除实例根目录及其中的数据库。放在实例根目录之外的区域只列出，加 `--delete-external-areas` 才删除。账号目录、模型、实例之外的 Workspace 等主机资源不受影响。

Linux 退役先对照[服务账号清单](docs/deployment-configuration.md#linux-服务账号)核对外置单元、归属和回滚；有登记的系统单元时安装器拒绝删除实例。由获授权的维护者先停止或移交单元，检查在途工作、其他实例依赖、目录属主、补充组、socket ACL、凭证授权和动态状态目录，处理专属残留并保存验收回执，再移除对应清单记录和退役实例。共享账号、发行版账号、未知来源账号和共享依赖继续保留。安装器不创建或删除主机账号。

## 外部下载

仓库自带 Python 依赖声明、前端第三方库和全部设计文档，安装与运行 Portal 本身不需要下载别的仓库。下面这些下载只发生在启用对应功能时，没有启用就不会发生。

| 功能 | 下载来源 | 版本由谁固定 | 何时发生 |
| --- | --- | --- | --- |
| Codex、Kimi 的命令行 | npm 仓库（`@openai/codex`、`@moonshot-ai/kimi-code`） | 更新检查按各 Provider 声明的发布通道或版本范围选定，实际版本记录在 Provider 状态里 | 添加该 Provider 的账号，或执行 Provider 更新时 |
| DeepSeek DSH 运行时 | npm 的 `@deepseek-ai/dsh`、`@deepseek-ai/dsh-llm` 和 `@deepseek-ai/cordis` | Provider 更新器分别解析前两包的 `next` 版本，按选定 LLM 包的 peer dependency 安装 Cordis，将版本写入运行时清单 | 制备或更新 DSH 账号运行时时 |
| Claude Code | PyPI 的 `claude-agent-sdk`，以及 GitHub 上 `anthropics/claude-agent-sdk-python` 同一发布标签里记录的命令行版本 | 随所选的 SDK 发布版本 | 添加 Claude 账号，或执行 Provider 更新时 |
| OpenCode | GitHub `anomalyco/opencode` 的发布标签源码压缩包，以及 npm 的构建编译器 | 版本和压缩包的 SHA-256 写在 `execution/providers/opencode_sdk_build.py` 里，摘要不符时构建失败 | 启用 OpenCode Provider 并构建运行时时 |
| 论文阅读器前端 | npm，按目录里的 `package-lock.json` 安装 | 锁文件 | 在 `management_portal/features/paper/reader_app` 里重新构建时；仓库已带构建输出，不重新构建就不下载 |
| 浏览器自动化测试运行时（TAU） | npm 的 Playwright 包及其匹配的 Chromium | `management_portal/features/test_framework/tau_runtime/package-lock.json` | 在服务测试工作台的实例里安装该可选运行时时；基础安装和普通 `test` 安装不包含它 |

Provider 运行时和模型保存在实例指定的位置。读者前端重新构建时，npm 在构建目录中安装依赖。离线环境提前把对应来源镜像到内网，或者不启用这些功能。

## 平台说明

Linux 由实例已批准的非 root 用户运行安装器。新装登记当前账号名、UID/GID，实例服务继承该账号的 systemd 用户管理器身份。已有实例先核对当前运行人，再登记默认账号。需要系统单元或不同身份时，由服务负责人说明复用不足、权限范围、隔离收益和退役计划，经实例管理员批准后，由获授权的主机维护者部署。持久账号和 `DynamicUser` 均适用。

安装前和更新前检查清单和实际定义，维护者按同一路径定期审计；旧实例缺清单时，审计会提示登记。主机系统单元的路径和权限验收由维护者留证，审计命令只读取配置。操作与清单字段见[服务账号清单](docs/deployment-configuration.md#linux-服务账号)。

macOS 使用 launchd，Windows 由用户态监督器运行组件。Windows 与 macOS 的桌面启动器调用同一套命令。两个平台的依赖、IPC、登录和 Resident 对话仍需在对应主机上验证。

<a id="telepus"></a>
## 接入 Telepus

当前主分支支持在 Portal 内配置本站渠道。公开 v1.1.0 尚无后续群聊及自部署配置入口。已安装的实例按本指南的代码更新流程升级，保留原实例目录，切勿再次运行创建命令。未安装 Telepus 的裁剪包需要换用包含该功能的发行内容。

### 站点管理员

1. 打开 **Portal 管理 → Telepus**。首次安装没有 Bot、联系人和群。Linux 使用本用户的 systemd，macOS 使用 launchd。确认实例服务管理可用。通过回环地址或可信 HTTPS 访问管理页。
2. 需要 Telegram 时，在 BotFather 创建专用 Bot，私下复制 Token 到密钥框，填写公开站点署名，选择“验证并保存”。核对返回的用户名、数字身份和隐私状态。检查只调用 getMe 和 getWebhookInfo，不拉取消息或删除 Webhook。请勿把密钥放在联系人、群、工单、命令行或示例配置中。
3. 在需要的渠道选择“启用或恢复”。接收器和共享回复组件会按实例登记。微信单独工作时无需 Telegram 凭据。重复启用可修复缺少的服务定义。停用一个渠道保留另一个渠道所需的共享回复组件。
4. 进程状态、上次 Bot 校验和实际收发是三项独立检查。请让用户完成下方的私聊收发检查。群联调会公开发言，应单独获得群成员同意。
5. Windows 当前用户服务处于实验阶段。已模拟服务定义、重复启用和停止，尚未通过 Windows 真机的登录、注销、异常退出、升级及重启验收。暂不支持 SCM 或系统级开机启动承诺。macOS 的 launchd 验证使用模拟管理器，部署到真机后仍需确认服务状态。

### 个人设置

- 先设置个人助手可用的执行账号。在 Telegram 私聊管理员确认过的 Bot，发送 /start 获取自己的数字用户 ID。在 **个人设置 → Telepus** 保存该 ID，再发送 /help 和一条普通问题，核对手机助手的回复。已有联系人面板仍然可用。数字用户 ID 与站点 Bot Token 用途不同。
- 微信选择“微信扫码绑定”，用本人手机扫描并确认。需要数字验证码时按页面提示输入。绑定后可调整聊天室提及、待回答问题和自动执行失败提醒。管理员已停用微信时，请先恢复渠道。

### 仅同步与群聊值守

1. 把本站 Bot 加入目标群，允许发送文字。填负数群 ID，点击“核实群和发言权限”，核对群名。邀请链接不能代替 ID。隐私模式可能限制普通消息，请检查 BotFather 和群权限。管理员核实过程不会试发消息。
2. 每个群选择独立的专用聊天室，也可由当前登录的管理员新建。选择已有桥接成员或在指定项目的 Lineage 新建。授权后该成员参加专用房间的权限计算。确认成员已了解公开和留存范围再保存。自定义权限方案需允许桥接成员在该房间读取和发布消息。
3. 默认“仅同步”双向转发新文字，无需为群选择模型。群内普通发言不会启动答疑。开启值守时，每群独立选择本站直连模型成员，或选择已登记的直连模型账号新建。填写公开名称及该群可公开的资料。已有成员需使用 pure 预设，关闭私人历史、子代理和申请权限。重新配置成员后回到本群重新校验并保存。
4. 群内使用提及或 /ask@机器人用户名 发起提问。有效追问需由同一人在同群、同话题回复机器人的近期答复。仅在需要时查阅本群公开上文。解除绑定停止双向转发，保留已有记录。

### 升级与故障恢复

- 更新前备份实例数据库、配置和私有密钥目录，限制备份读者。运行安装器的更新预检。先解决重复房间、Bot 身份冲突、停用状态与服务依赖冲突，再重试。仅有群绑定的实例也会检查 Telegram 和共享组件。
- 旧版密钥 telepus_telegram_bot.key 和站点群配置仍可读取。通过管理入口保存后，私有快照 secrets/telepus.json 管理本站密钥和配置。联系人、游标和消息仍在实例数据库。回滚时先停用接收器，按同一备份点还原代码、配置、私有快照和数据库，检查旧凭据是否仍有效，并确认只运行一个接收器。外部已发送的消息无法通过回滚撤回。
- 无效 Token 或网络异常时保留原凭据。Webhook 已占用时先在原服务处理。遇到轮询冲突，停止其他实例、脚本或旧服务的重复接收器，再启用本站。不要用第二个 getUpdates 进程测试在线 Bot。
- 更换凭据前停用 Telegram。同一 Bot 换密钥后可保留绑定和游标。换成不同的 Bot 需确认新身份，重新核实并绑定目标群，再恢复接收。私聊用户请先与新 Bot 建立对话。
- 群配置中的“诊断”检查群可达性、发言权限、桥接权限和答疑配置。失效的值守需重新保存，通过校验前可使用仅同步。服务部分启动时刷新实际状态，修复服务归属、账号或网络后重试。
