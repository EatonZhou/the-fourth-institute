# 1. Quick Start：先把个人本地 Portal 跑起来

> **先定个心丸**：这一页只带你做一件事——**在你自己的机器上跑起一个个人本地版 TFI Portal**，接上第一个 AI 账号，和你的个人 AI 助手聊上天。  
> 先不用操心服务器、域名、HTTPS 或团队内网——等你玩顺手、想拉全队一起用时，再去读下一篇 [升级到团队版](02-team-deployment.md)。

---

## 第一步：人类只需要准备两样东西

在喊你的 AI Agent 干活之前，你只需要先准备好下面两样前提：

1. **一台能运行 Linux 的机器**（目前仅正式支持 Linux；需要 Python 3.12 环境，支持 `systemd` 用户服务）。个人开发机、实验室工作站或虚拟机都可以。
2. **至少一个可用的 AI 账号**，二选一即可：
   - **订阅制 CLI 账号**：如 OpenAI Codex（ChatGPT 订阅）、Claude Code（Claude 订阅）、Kimi Code 或 Google Antigravity 订阅账号；
   - **模型 API Key**：任意支持 OpenAI Chat Completions、OpenAI Responses 或 Anthropic Messages 协议的 API 服务商（官方 API、第三方中转或本地自建模型均可）。

> **省心提示**：安装器会自动在代码目录旁边为你准备好独立的 Python 虚拟环境、PostgreSQL 16 数据库、NATS 消息总线和 Node.js，**不需要**你手动折腾系统级数据库安装，也不会污染系统全局环境。

---

## 第二步：装上本地实例，并创建首位管理员

如果你手边已经有常用的本地 AI 编程助手（例如 Claude Code、Codex、OpenCode 等），最省事的做法是：**直接把本仓库克隆下来，再把下面折叠块里的内容贴给你的 AI，说一句：“帮我在本机装一个叫 `my_portal` 的 TFI Portal 实例，并给我生成首位管理员初始化链接。”**

当然，你也可以自己按折叠块里的几条命令亲自运行。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 或自己动手的安装与初始化命令</summary>

### 1. 组装安装工程并创建实例

在仓库根目录执行（请使用**普通非 root 用户**运行，实例数据会自动建在代码目录之外的 `~/.local/share/tfi/instances/<名称>`，并登记在 `~/.config/tfi/instances.json`）：

```bash
# 1）组装并校验示例安装工程
python3 prepare_install.py

# 2）创建并自动启动本地实例（默认仅监听本机，确保安全）
python3 code/scripts/install_tfi_release create \
  --engineering .build/example_instance/engineering/manifest.json \
  --name my_portal
```

- 如需自定义数据存放位置，可附加 `--root <绝对路径>`（不能落在代码目录内）。
- 安装器会自动挑选本机空闲端口（Web、PostgreSQL、NATS）并注册隔离的 `systemd` 用户服务（前缀 `tfi-<名称>`）。

### 2. 检查服务状态并生成首位管理员链接

```bash
# 查看实例状态与访问端口
python3 code/scripts/install_tfi_release status --instance my_portal

# 创建首位管理员（Portal 不开放自助注册，首个账号自动成为 Portal 管理员）
python3 code/scripts/install_tfi_release first-admin \
  --instance my_portal --username yourname
```

- `first-admin` 会把一次性初始化链接写入实例目录下的 `secrets/first-admin-link.txt`（为了安全，默认不直接把完整链接打印在公共终端里）。
- 如果使用底层脚本 `scripts/portal_setup.py first-admin`，也可以指定 `--display-name` 和 `--url`。

### 3. 日常启停、改端口与卸载速查

```bash
python3 code/scripts/install_tfi_release list
python3 code/scripts/install_tfi_release stop   --instance my_portal
python3 code/scripts/install_tfi_release start  --instance my_portal

# 改端口前须先停止实例
python3 code/scripts/install_tfi_release configure-ports --instance my_portal --release-port 28300

# 仅更新代码（保留全部数据，数据库自动迁移）
python3 code/scripts/install_tfi_release update-code --instance my_portal

# 彻底退役删除实例（默认保留外部目录和主机 AI 账号目录）
python3 code/scripts/install_tfi_release retire --instance my_portal
```

</details>

### 在浏览器里完成首次登录与账号加固

1. 用本机浏览器打开 `first-admin` 生成的初始化链接（位于实例的 `secrets/first-admin-link.txt`）。
2. 在“加入 Portal”页选择 **我自己**，设置一个强密码（至少 12 位，包含大小写字母、数字、符号中的至少三种），完成创建并登录。
3. **强烈建议顺手做一步安全加固**：点右上角你的头像 → **菜单** → **账户安全**，添加一个 **Passkey**（指纹/面容/安全密钥）或开启 **双重身份验证（TOTP）** 并妥善保存只显示一次的恢复码。

---

## 第三步：注册你的第一个 AI 账号（让 Resident 活起来！）

刚登进 Portal 时，你会看到界面已经很完整，但这时候直接找 AI 说话它还不会回复——因为 **Resident 本身只是“工位与灵魂”，它干活需要绑定一个“AI 后端大脑”**。

### 30 秒看懂 Portal 里的 AI 账号三层结构

- **Provider（运行器）**：AI 用哪套工具链来读写文件、跑命令、调工具。Portal 目前内置支持 **Codex、Claude Code、Kimi Code、DeepSeek Harness（DSH）、OpenCode、Google Antigravity** 以及 **直连 Model API**。
- **执行账号（Execution Account）**：你真金白银买来的凭据，分为**订阅账号**（在网页里扫码或输授权码登录）和**模型 API**（填接口地址和 API Key）。
- **Backend 角色（Backend Role）**：像“岗位默认配置”一样（比如 `default` 是全站默认 AI），决定新建的 Resident 和个人助手默认用哪个账号、哪个模型。

打开右上角头像菜单 → **Portal 管理** → **AI Backend**，点击顶部的 **添加 AI 后端**，按你手上的账号选下面任意一条路即可：

### 路线 A：接入订阅制账号（Codex / Claude Code / Kimi Code / Antigravity）

1. 选择 **接入订阅帐号**，挑好对应的 Provider，给账号起一个好认的名字。
2. **如果你之前还没在这台机器上登录过它**：保持默认不勾选复用，直接保存。页面会自动帮你准备该运行器的环境，并弹出登录引导——
   - **Codex**：页面展示设备码和授权链接，点链接完成浏览器授权即可；
   - **Claude Code**：点授权链接拿到一次性返回码，粘贴回弹窗提交；
   - **Kimi Code**：先选好账号所属区域（**中国区 / 国际区**），再按提示完成设备授权；
   - **Antigravity**：按页面引导完成回调授权。
3. **如果你以前已经在这台机器的终端里登录过它（超级省事，但有一个大坑！）**：
   - 勾选 **使用本机已有登录**，Portal 会自动扫描本机未登记的账号目录（也可以点“浏览”手动选目录），选中保存即可直接复用。
   - **⚠️ 千万别踩这个坑**：**永远直接填原有账号目录路径，绝对不要把凭据目录复制一份给 Portal！** 如果复制成两份，终端 CLI 和 Portal 各自持有一份 refresh token，一边一刷新，另一边立刻登录失效。共享同一个目录，两边就能和平共处。

### 路线 B：接入模型 API（支持“跨协议魔法”！）

1. 选择 **新增模型 API**，填好连接名称、接口地址（Base URL）、API Key，并在“模型列表”里逐项添加模型名、选好默认模型和支持的推理强度。
2. 不确定服务商支持哪些协议？展开 **高级设置** 点一下 **检测接口协议**，Portal 会发极短的探测请求自动勾选上游原生支持的协议（注意只勾选上游真实支持的协议）。
3. **一个特别好用的黑科技——本机跨协议转换**：Portal 能在你本机自动做协议翻译，让 **Claude Code 跑在 OpenAI 接口上**，也能让 **Codex 跑在 Anthropic 接口上**（而且读写文件、执行命令的工具仍由所选运行器在本地完成）。所以即使你手里只有一家服务商的 API Key，也能照样体验多种顶级 Agent 运行器。

### 最关键的临门一脚：测试并点亮默认 AI

账号保存后，**千万别忘了完成这一步**：

1. 在弹窗里点击 **测试并完成**（已保存的账号可以在列表中点 **设置与测试**），并**勾选设为默认模型偏好 / 用作默认 AI**。
2. 等真实连通性测试通过，全站的 `default` Backend 角色就正式点亮了！

> **小提醒**：Codex 列表里的“设为默认路线”只是 Codex 内部多个账号之间的默认值，**不能替代**全站的“默认 AI”。想让个人助手正常开口，一定要完成上面“测试并设为默认 AI”这一步。

<details>
<summary>🤖 人类可跳过｜给 AI Agent 看的账号目录、密钥安全与 HATG 登记细节</summary>

- **用 AI 协助注册后端**：如果不想手工在网页点点点，也可以直接让本机 Agent 通过 HATG ISA 或管理页完成配置，核心指令如下：
  - `ListProviders`（`include_runtime=false` 可快速读取接入目录；`refresh=true` 查询可用版本）
  - `RegisterProviderAccount`、`UpdateProviderAccountRegistration`、`DeleteProviderAccount`
  - `OpenProviderAccountLogin`、`GetProviderAccountLogin`、`UpdateProviderAccountLogin`、`CancelProviderAccountLogin`
  - `CreateModelApi`、`UpdateModelApi`、`ListModelApis`、`CheckModelApi`
  - `ListBackendRoles`、`UpdateBackendRole`
- **目录与密钥边界**：
  - 订阅账号目录保存在 `config.account_dir`（必须为规范绝对路径，拒绝软链接），位于实例可退役目录之外；删除登记或退役实例都不会删掉主机账号目录。
  - API Key 通过一次性 `secret` 提交，服务端以 `0600` 权限原子写入实例根目录的 `secrets/<api_id>.key`，数据库只保存路径，永不回显到对话、日志或前端状态。
- **局域网模型 API 避坑**：如果接入的是局域网内部署的自托管模型（如 vLLM / SGLang / Ollama），同时站点配置了出站代理，务必在 **Portal 管理 → 网络设置** 的 `NO_PROXY` 中把对应主机或网段加入绕过名单。
- **排查测试失败**：测试未通过时，管理页会显示脱敏后的诊断分类与“显示详细日志”按钮（含 HTTP 状态与耗时，不含密钥和正文），可直接复制诊断信息给 AI 定位原因。

</details>

---

## 第四步：说出第一句“你好”，走完个人最小闭环

现在你的本地 Portal 已经彻底活过来了！花 5 分钟做完下面四件小事，你就能立刻体会到它和普通聊天工具的不同：

1. **找你的个人助手聊一句**：点顶栏的 **Society（社群）**，点击左侧列表最顶上的 **Ask Me Anything**，打一句“你好，介绍一下这个 Portal 里我现在能用什么功能？”。收到回复，说明整条链路全部打通！
2. **体验随手“归档到知识库”**：打开顶栏 **项目（Project）** → 逛逛开源包自带的 **元胞自动机研究** 示例项目，或者点 **Society** 左侧“我的项目”旁的 `+` 新建一个属于你自己的 Project。和 Resident 讨论完一个想法后，直接说一句“把刚才的结论归档到这个项目的知识库里”，它会先给你预览条目，确认后便会获得一个永久的统一资源 ID（形如 `decision_xxxxxxxxxxxx` 或 `insight_xxxxxxxxxxxx`）。
3. **试试 `Ctrl+K`（macOS 为 `⌘K`）全局搜索**：粘贴任意资源 ID，秒开对应知识条目、论文、代码或工作台；把这个 ID 直接贴进发给任何 Resident 的消息里，它就能自己去读，不用你反复复制粘贴一大段背景。
4. **习惯一下“发完消息不用干等”**：给 Resident 发消息就像给同事留言——它空闲时立刻干活，忙碌时你的新消息会自动排进队列；你可以随时切换去别的页面，右侧边缘带角标的**消息列表**会在它有回复、提问或需要你审批时提醒你。

---

**🎉 恭喜通关个人本地版！**  
想让整个团队 24 小时一起用上它？继续读下一篇 👉 **[2. 升级到团队版：服务器、网络与多人协作](02-team-deployment.md)**。  
如果你只想先一个人玩出花样，也可以直接跳到 👉 **[4A. 日常玩法（上）：个人幕僚与打破网页边界](04a-personal-and-communication.md)**。
