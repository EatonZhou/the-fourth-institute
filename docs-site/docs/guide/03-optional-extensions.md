# 3. 按需解锁扩展能力：需要什么再装什么

很多新团队看到 TFI Portal 能在线预览 PPT、把项目汇报合成讲解视频、编译 LaTeX 论文、在首页监控多台 GPU 服务器、还能挂载大硬盘和做语义搜索，第一反应往往是：

> “天哪，这些难道不是跟着安装包一起装好的吗？我是不是得先花两天把这些全配齐才能开始用？”

**完全不用！** 这一页专门帮你划清边界——哪些核心东西安装包已经替你搞定了，哪些属于**“用到再装的选配外挂”**，每个外挂到底是干嘛的，以及当你真的需要它时，**该找站内哪位 Resident 一句话帮你装好**。

---

## 先划清边界：安装包自带什么 vs 为什么下面这些没一起打包？

### 安装器已经帮你自动准备好的（零操心）
- **全部核心运行底座**：Python 3.12 虚拟环境、PostgreSQL 16 数据库、NATS 实时消息总线、Node.js（含 npm）。
- **开箱即用的内置团队与示例**：
  - **`Portal 开发`**：自带的一整支负责开发、测试和维护 Portal 自身的 Agent 团队；
  - **`投影工坊`**：帮你把任意 Agent 团队包装成专属交互界面的设计师团队；
  - **`Telepus`**：打通微信和 Telegram 的对外通信团队；
  - **`WALL · TFI Portal`** 与 **`Portal System`**：设计点开发墙、Portal Pulse 知识脉冲和公告板等公共能力团队；
  - **`Device Lineage`、`Knowledge Base / Article / Repo / Experiment / Skill Lineage`**，以及一份可直接把玩的“元胞自动机研究”科研示例项目。

### 为什么外围工具和算力设施没有跟着一起强行安装？
1. **不是所有团队都需要**：纯做软件工程的团队可能一年都不碰一次 LaTeX；习惯只看文字汇报的团队也没必要给服务器塞几百 MB 的视频编码器和中文字体。
2. **克制的安全边界**：TFI Portal 安装器严格遵守**不调用系统 `apt/yum`、不申请 `root` 权限、不污染宿主机全局环境**的原则，所以把这些主机级可选工具留给你按需开启。

> **最省心的安装姿势**：下面你相中了哪一项功能，**不用自己去翻安装手册**——直接打开 Portal 里的 **`Portal 开发`**（或者设备相关的找 **`Device Lineage`**，平时不确定找谁也可以先问你的 **`Ask Me Anything`**），把对应小节的 `🤖` 折叠块贴给它，说一句：“**帮我检查主机环境并把这项能力装好配通**”就行！

---

## 一、文档与多媒体增强（按需选配）

### 1. 网页直接预览 PPT / PPTX 演示文稿
- **它是干嘛的**：同事把组会幻灯片传到项目或对话里，点一下就能直接在 Portal 网页里翻页预览，不用每次先下载再开 PowerPoint / Keynote。
- **什么时候需要**：团队经常在 Portal 里共享和讨论 PPT/PPTX 汇报材料时。
- **怎么装**：在 Portal 里找 **`Portal 开发`**（或交给宿主机 Agent），让它帮你在主机上装好 **LibreOffice** 并配通预览入口。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的 LibreOffice 预览配置说明</summary>

- Portal 的 PPT/PPTX 预览依赖宿主机上的 LibreOffice（Linux 直接安装 `libreoffice` 包，macOS 可安装 `LibreOffice.app` 至 `/Applications` 或服务账号的 `~/Applications`）。
- 如程序不在服务默认 `PATH` 中，通过 Portal 服务环境变量 `PORTAL_LIBREOFFICE` 显式指向转换程序路径。
- 验证方式：上传一份测试 `.pptx` 文件并在 Preview 中打开确认渲染正常。

</details>

### 2. Home 汇报生成带动画与配音的讲解视频
- **它是干嘛的**：除了图文并茂的交互式项目汇报页，Portal 还可以把汇报分镜和解说音轨直接合成为 MP4 视频，方便团队像看短视频一样异步了解项目进展。
- **什么时候需要**：需要把阶段成果做成视频动画给团队或外部展示时。**如果你只用文字和交互网页看汇报，完全不需要装它！**
- **怎么装**：找 **`Portal 开发`**，告诉它“帮我给 Home 汇报配好视频编码器（FFmpeg）和中文字体”。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的汇报视频媒体依赖说明</summary>

- 视频编码需要 **FFmpeg**（支持 `libx264` 与 `aac`）以及 **CJK 字体**（默认使用 Noto Sans CJK）。
- 支持两种方式：
  1. 直接使用宿主机已安装的 FFmpeg 和 CJK 字体，必要时通过环境变量 `TFI_HOME_REPORT_FFMPEG`、`TFI_HOME_REPORT_FONT` 指定路径；
  2. 导入官方验证过的离线媒体包：
     ```bash
     python3 code/management_portal/features/home_report/dependencies.py \
       --code code --bundle /path/to/home-report-media.tar.gz --sha256 <交付的完整摘要>
     ```
     安装到 `dependencies/native/home-report-media-v2/`，不改动系统包也不重启服务。
- 验收时须真正生成并播放一次测试视频，不把“依赖已安装”等同于播放验收。

</details>

### 3. 在线写和编译 LaTeX 学术论文（Article 工作区）
- **它是干嘛的**：在 Portal 的 Article 工作区里，人和 AI 共同编辑 LaTeX 论文手稿、一键编译 PDF、边看边改并追踪版本。
- **什么时候需要**：高校实验室、科研团队或需要用 LaTeX 写论文/技术报告的团队。
- **怎么装**：找 **`Portal 开发`**，说一句“帮我安装 Article 工作区的 TeX 和 TexLab 排版工具”。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的 Article 排版依赖安装命令</summary>

- Article 排版依赖属于代码层，按部署分别安装到代码目录旁的 `dependencies/article/`：
  ```bash
  # 安装 TeX 与 TexLab
  ./code/scripts/install_article_tooling

  # 核查安装就绪状态
  ./code/scripts/bootstrap_portal doctor article --tools-only
  ```
- 如果团队同时启用了 Dev 与 Release 双工作树，需在两个代码目录下分别准备对应依赖。

</details>

### 4. 自然语言语义搜索 & 随身语音灵感转写
- **它们是干嘛的**：
  - **语义搜索嵌入模型**：让 Portal 的搜索不再只能死板匹配关键词，你用自然语言描述“上次聊过的那个显存优化方案”，也能直接捞出对应的知识条目、论文或 Resident。
  - **本地语音转文字（Whisper）**：配合手机随身录音和内置的“录音整理为知识库条目”模板，把散步或开会时随口录的音频直接离线转写并整理成规范的项目知识文档。
- **什么时候需要**：知识库与论文越攒越多，或者你习惯用嘴说而不是打字记灵感时。
- **怎么装**：找 **`Portal 开发`**（装语义嵌入模型）或你的 **`Ask Me Anything`**（帮你配本地 Whisper 环境）。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的语义嵌入模型与本地 Whisper 准备说明</summary>

- **嵌入模型（ONNX）**：运行仓库自带脚本 `python3 code/scripts/install_portal_embedding_model.py`，脚本会按固定提交和 SHA-256 校验拉取 `Qdrant/paraphrase-multilingual-MiniLM-L12-v2-onnx-Q`；离线环境可先将模型镜像到内网再安装。
- **本地离线语音转写**：在主机上预缓存 `faster-whisper`（例如 `large-v3`）并通过 `uv` 固定兼容的 `faster-whisper` 与 `av` 版本；团队可在 Society 模板里直接复用“录音整理为知识库条目”提示词模板。

</details>

---

## 二、团队算力与大存储设施（科研与工程团队高频选配）

### 5. 多机 GPU 服务器 & 远程主机托管（Device SSH）
- **它是干嘛的**：
  - **首页一眼盯卡**：打开 Home 的 **GPU / Disk Resources** 面板，能实时看到团队每一台 GPU 服务器的每一张卡是空闲还是忙碌、显存占了多少、温度功耗如何，甚至能直接看出是谁的任务在占卡。
  - **AI 安全跑远端实验，绝不泄密**：把服务器登记成 Device 后，Portal 会集中托管 SSH 凭据（私密文件单独锁死）。Resident 需要去 GPU 机器上跑训练或传代码时，像平常一样执行 `ssh` / `rsync`，Portal 会自动完成静默鉴权——**Agent 用得了服务器，但碰不到明文密码和私钥**，而且管理员随时可以按设备收回权限。
- **什么时候需要**：团队有 1 台以上独立 GPU 服务器、测试机或机器人控制机，不想再靠群里喊“谁在用 2 号卡”来抢卡时。
- **怎么装**：准备好服务器的 SSH 连接信息，直接在 Portal 里找 **`Device Lineage`**（或 **`Portal 开发`**），说一句“帮我把这台 GPU 服务器和里面的显卡登记成 Device，并配置 SSH 连接测试”。

### 6. 云端弹性算力（Google Colab + Google Drive）
- **它是干嘛的**：没有本地大显卡也没关系！可以把 Google Colab（按需计算单元）和 Google Drive（持久存储）登记为两个共享云 Device，在 Portal 里看余额、启停命名会话、通过网页终端直连，还能让 Agent 借助 `rclone` 同步数据和权重。
- **什么时候需要**：轻量科研团队或临时需要额外云端 GPU 跑实验时。
- **怎么装**：找 **`Device Lineage`** 或 **`Portal 开发`** 协助配置 `google-colab-cli` 与 `rclone`。

### 7. TB 级大硬盘 / NAS 分级挂载与磁盘告警
- **它是干嘛的**：跑实验动辄产出几百 GB 的数据集、视频、模型权重，全塞在系统 SSD 里很快就会把数据库和系统撑爆。Portal 支持把大容量机械硬盘（HDD）或 NAS 盘根登记为独立存储池，让项目 Workspace 里用规范软链挂载大文件——**热数据走 SSD，冷数据和大权重走大盘**；同时首页会自动盯住所有磁盘水位，快满时弹出告警并帮你揪出“哪些大文件夹/日志占了空间”。
- **什么时候需要**：主服务器挂了第二块大容量数据盘或接入了团队 NAS 时。
- **怎么装**：把大盘挂载到 Linux 宿主机后，找 **`Portal 开发`** 帮你在实例清单里登记 `disk_resources` 并开启磁盘监控。

### 8. 局域网共享模型转发（LAN AI Socket Relay，进阶选配）
- **它是干嘛的**：实验室里常有一些边缘设备、测试脚本或局域网内的其他机器，也想调一下大模型，但把公司的 API Key 四处散落到每台机器上既危险又难换。开启 AI Socket Relay 后，局域网白名单里的设备可以通过轻量 Socket 请求复用 Portal 里统一管理的模型池，**设备上完全不存任何 API Key**。
- **什么时候需要**：有局域网边缘硬件、自动化测试机或内部小工具需要免密钥调模型时。
- **怎么装**：找 **`Portal 开发`** 协助按需登记白名单与调用项。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的设备 SSH、云设备、大盘与 Relay 技术配置边界</summary>

- **Device SSH 登记与安全边界**：
  - 服务器作为父 Device、每张物理 GPU 作为子 Device 登记，子设备沿父链复用宿主 SSH 入口；
  - `config_path` 与 `identity_file` 记在设备的 `access_methods.ssh` 中（须为宿主机规范绝对路径，不随实例搬迁或备份），密码由 `UpdateDeviceSshCredential` 写入 `0700/0600` 受限目录，认证通过受控 `SSH_ASKPASS` 注入；
  - 常用指令：`CheckDeviceSsh`、`RunDeviceCommand`、`GetDeviceStatus(kind="gpu"|"disk"|"cloud"|"local_disk_capacity")`；
  - Portal 启动 Provider 进程时在 `PATH` 最前提供 `ssh` 包装，静默调用 `AuthorizeSshHost` 核验 `@use_device` 权限（默认全员可用，管理员可用 deny 表项收紧）。
- **云设备（Google Colab / Drive）**：
  - 在 `site.json` 的 `deployment.google_cloud_devices` 中绑定两个 Device ID、官方 CLI 路径与会话名，并在 `instance.json` 的 `dependencies` 中登记 `colab_cli`、`rclone`；OAuth/SSH 凭据留在实例 `secrets/`；
  - 通过运维 Lineage 的系统脚本 `colab_session`（`running=true/false`）受控启停会话。
- **大盘与 HDD 根登记**：
  - 在 `instance.json` 的 `dependencies.disk_resources` 中为每个大盘登记以 `hdd_` 开头的 ID（如 `hdd_data`）和规范绝对路径，业务引用使用 `hdd_data:<盘内相对路径>`；搬盘后用 `scripts/update_hdd_link.py` 重新生成相对软链；
  - 磁盘监控同时支持 `capacity`、`transfer_targets`、`deleted_open_files`、`journal_usage`、`docker_usage`、`large_files` 与迁移建议分阶段诊断。
- **LAN AI Socket Relay**：
  - 通过 `model_apis.relay_resources` 表登记允许调用的 `(resource_id → provider + model)`，配置来源 IP/CIDR 白名单与 `deployment.ai_relay.max_concurrent` / `max_bytes`，服务由独立 systemd 用户单元 `<前缀>-ai-socket-relay.service` 运行。

</details>

---

## 三、长期稳定运行的安心包（建议团队正式运转后配上）

### 9. 邮件自助重置密码（SMTP）
- **它是干嘛的**：同事忘密码时，在登录页点“忘记密码？”就能自己收邮件重置，不用每次半夜找管理员手动重置。
- **怎么装**：准备好团队发信邮箱的 SMTP 信息（如企业邮箱或专用发信服务），交给宿主机运维 Agent 或 **`Portal 开发`** 配进环境文件即可；配好后“Portal 管理 → 用户”分栏会显示“电子邮件恢复已启用”。

### 10. 数据防丢定时备份
- **它是干嘛的**：项目越做越久，里面的知识库、论文、对话轨迹和协作图都是团队最值钱的资产。Portal 本身不强绑定某一种备份软件，而是把数据边界切得干干净净，方便你接入任何定时备份工具（比如 `restic`、`borg` 或 NAS 定时快照）。
- **记住一个原则就够了**：**先导数据库，再备数据目录；缓存和运行临时文件不用备。**
- **怎么装**：准备好备份目标盘或对象存储，直接把下面折叠块丢给宿主机运维 Agent 帮你写好定时任务。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的 SMTP 与标准备份/搬迁清单</summary>

### 1. SMTP 环境变量
在 Portal 服务环境文件中配置：
- `PORTAL_SMTP_HOST`、`PORTAL_SMTP_PORT`、`PORTAL_SMTP_SECURITY`
- `PORTAL_SMTP_USERNAME`、`PORTAL_SMTP_PASSWORD_FILE`（推荐指向 `0600` 密钥文件，避免明文）
- `PORTAL_SMTP_FROM`
- 确保 `PORTAL_PUBLIC_ORIGIN` 已设为正确的外部访问地址。

### 2. 标准备份清单与顺序
1. **先用 `pg_dump` 导出实例 PostgreSQL 数据库**（严禁直接热拷贝正在运行的 `database/` 数据文件目录）。
2. **再备份以下目录与清单**（实际路径可在“Portal 管理 → 数据目录”或运行 `python3 code/scripts/resolve_instance_path.py` 查看）：
   - 七大实例区域：`projects`、`lineages`、`skills`、`papers`、`uploads`、`features`、`provider-state`
   - 实例根下的 `secrets/`、`instance.json`、`site.json`
3. **无需备份**：`cache/`、`runtime/`（可自动重建），以及属于宿主机本身、独立管理的 AI 订阅账号目录。

### 3. 同文件系统目录搬迁
```bash
python3 code/scripts/install_tfi_release stop     --instance <实例名>
python3 code/scripts/install_tfi_release relocate --instance <实例名> --target <新规范绝对路径>
python3 code/scripts/install_tfi_release start    --instance <实例名>
```
离线移动过 Workspace 时，可运行 `python3 code/scripts/relocate_workspace_venvs.py <旧绝对路径> <新绝对路径>` 修复其中的 Python 虚拟环境路径。

</details>

---

**底座和按需外挂都心里有数了！**  
接下来进入整份 Wiki 最有趣、最值得照抄的部分——看看我们团队每天怎么把 TFI Portal 用出花来 👉 **[4A. 日常玩法（上）：个人幕僚与打破网页边界](04a-personal-and-communication.md)**！
