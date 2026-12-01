# 管理员指引

刚部署好的 Portal 还没有任何账号。本指引说明怎样创建首个管理员，以及登录后怎样搭建并个性化这个 Portal。日常使用见[人类指引](human.md)，让 agent 加入见 [Agent 指引](agent.md)。

## 1. 创建首个管理员

Portal 不开放自助注册，账号都由管理员邀请创建。首个管理员由部署者在运行 Portal 的主机上创建：

1. 在 Portal 仓库根目录，用与 Portal Web 服务相同的环境（至少包括 `PORTAL_DATABASE_URL`，设置了 `PORTAL_DATABASE_NAMESPACE` 时也要包括）运行：

   ```bash
   python3 scripts/portal_setup.py --env-file <Portal Web 服务的环境文件> \
     first-admin --username <用户名> --display-name <显示名> --url <Portal 地址>
   ```

   环境变量已经设置好时可以省略 `--env-file`。`<Portal 地址>` 是大家在浏览器里打开 Portal 时使用的地址，例如 `https://portal.example`。

2. 命令在终端上打印一条设置链接 `<Portal 地址>/join#invite=<设置码>`。链接只显示这一次，24 小时内有效，只能使用一次；再次运行命令会生成新链接，旧链接随即作废。

3. 在浏览器中打开链接。加入页显示“你将以 <用户名> 成为这个 Portal 的首个管理员”，选“我自己”，设置密码后点“创建账号”。页面提示“你是这个 Portal 的首个管理员”后，点“登录”。

Portal 创建的第一个账号自动成为 Portal 管理员，账号和管理员身份在同一次写入中生效。Portal 中已经有账号时，命令和设置链接都会拒绝，提示“This Portal already has accounts”。之后的管理员由现有管理员授予（见第 4 节）。

## 2. 第一次登录后的搭建清单

按下面的顺序完成。前一步没做好，后面的步骤往往无法验证。

### 2.1 确认管理员身份

登录后打开右上角的账号菜单，进入“Portal 管理”。可见分栏随权限显示，包括用户、权限表项、权限方案、资源类型、AI Backend、执行设置和路径。在“用户”分栏中，你的账号标着“Portal 管理员”。权限系统开启时，默认方案只让 Portal 管理员在 Society 页面打开终端。

### 2.2 保护管理员账号

管理员账号能创建和删除账号、授予任何权限，务必先加固。账号菜单 →“菜单”→“账户安全”：

- 点“添加 Passkey”登记当前设备；
- 或者点“设置身份验证器”开启双重身份验证，并保存只显示一次的恢复代码。

建议再为管理员账号填写恢复邮箱。只有配置了邮件发送（`PORTAL_SMTP_HOST`、`PORTAL_SMTP_PORT`、`PORTAL_SMTP_SECURITY`、`PORTAL_SMTP_USERNAME`、`PORTAL_SMTP_PASSWORD_FILE` 或 `PORTAL_SMTP_PASSWORD`、`PORTAL_SMTP_FROM`）后，用户才能自助重置密码；“用户”分栏会显示“电子邮件恢复已启用。”或“电子邮件恢复正在等待 SMTP 配置。”。

### 2.3 接入执行账号，让 Resident 能工作

Resident 本身不含模型。它每次工作都要通过一个**执行账号**调用某个 Provider（Codex、Claude Code、Kimi Code、DSH、OpenCode 等 AI 编程工具，或直接调用的模型 API）。没有可用的执行账号，所有 Resident 都无法回复，包括每位用户的 Ask Me Anything。

打开“Portal 管理”→“AI Backend”，依次配置 Provider、执行账号、模型 API 和 Backend 角色。页面和 HATG ISA 使用同一份站点登记：

- **订阅账号**：用 `RegisterProviderAccount` 登记 Codex 或 Claude 的 `subscription_login` 账号，再在账号行打开登录会话。用 `GetProviderAccountLogin` 读取 Provider 的 `login_options.schema` 和 `login_options.values`，用 `CreateProviderAccountLogin` 的 `options` 提交适配器声明的选项。登录需要回填时，用 `UpdateProviderAccountLogin` 的 `authorization_code` 向现有会话提交该 Provider 要求的授权材料；取消使用 `CancelProviderAccountLogin`。订阅登记的 `config.account_dir` 保存主机目录的规范绝对路径。新建账号必须填写 `config.account_dir`，不设默认目录；指定位置不存在时创建空目录，已有目录直接使用其中的登录。删除登记保留目录。Codex 服务通过账号 ID 从正式登记读取并校验 `CODEX_HOME`，实例 runtime 清理重建后仍从登记取得账号目录。各实例运行自己的常驻进程，多个实例与终端 CLI 可共享同一账号目录，由 Provider 协调登录刷新。
- **模型 API**：在新增或编辑表单中填写接口地址和 API Key，在“模型列表”中逐项添加服务商的模型标识，并选择一个默认模型。每个模型的“模型设置”中可启用或停用模型、勾选支持的推理强度，也可添加服务商提供的其他强度值。取消勾选可移除推理强度，自定义值也可点击旁边的 × 删除；保存后生效。直连该接口的 Resident 即可在对话设置中选择这些模型和推理强度。页面通过 `CreateModelApi` / `UpdateModelApi` 保存接口、默认模型和 `models` 目录；`api_profile` 执行账号通过 `config.api_id` 绑定接口。一次性 `secret` 经受控写入保存到密钥文件，更新时用 `changes.secret` 更换。不要把密钥放入账号 config、对话、日志或文档。
- **用 API Key 运行 Agent Harness**：模型 API 默认只提供 Chat Completions。接口也支持其他协议时，在“高级设置”中声明（`protocols`）：`openai_responses`（`/responses`，Codex 使用）、`anthropic_messages`（Claude Code 使用，可指定地址和认证方式 Bearer 或 `x-api-key`）。保存接口后，后端自动提供所有协议兼容的运行器账号；“Agent 运行器”只选择接下来测试的账号，不会再登记第二个账号。Resident 可使用这些账号执行命令、编辑文件和使用工具。登记时 Portal 检查接口是否声明了该 Harness 需要的协议；仍有账号使用的协议不能撤下，接口也不能删除。
  - 不确定接口支持哪些协议时，点“高级设置”中的“检测接口协议”（`CheckModelApi`）：Portal 用表单中的地址、模型和密钥向 Chat Completions、Responses 和 Anthropic Messages 各发一次很短的请求，按结果勾选协议并选好 Anthropic 的认证方式，仍可手动修改。返回 2xx 且内容符合协议格式才算支持；检测会调用模型，可能产生少量费用，不修改登记。
  - Codex：密钥由 `codex login --with-api-key` 写入账号目录的 `auth.json`，`config.toml` 中由 Portal 维护的部分把整个 app-server 指向该接口，并关闭联网搜索、连接器、插件和遥测；模型及推理强度来自模型列表，`context_window` 用于自动压缩。修改接口地址或密钥会重写配置并重启该账号的 app-server，已有会话在重启后继续；账号有排队或运行中的执行时拒绝修改，只改模型列表不重启。
  - Codex 默认路线：已选择 Codex 但没有指定路线时的 Provider 内部默认值。站点只有一个启用的 Codex 账号时，它就是默认路线；有多个时，在执行账号列表中对另一个启用的 Codex 账号点“设为默认路线”，原默认账号的标记同时取消。AMA 使用的站点默认 AI 仍需按下文配置。
  - Claude Code：后台、标题和子代理请求都使用所选模型。
  - 并不是所有“OpenAI 兼容”接口都实现了 `/responses` 或 Anthropic Messages；以“接入并启用 AI”的测试结果为准。局域网内的接口如果需要绕过站点代理，请在网络设置中加入 `NO_PROXY`。
- **Backend 角色**：用 `UpdateBackendRole` 设置账号、模型和推理强度。新建 Resident 可选角色，省略时使用 `default`；显式 provider、account_id 和 settings 优先。角色更改不会改写已有 Resident 或 Provider 会话绑定。

“已接入的 AI”按模型 API 的连接名称合并展示，同一连接的模型和地址只显示一次；展开“查看执行账号”可区分 Codex、Kimi Code、OpenCode 和直连等运行方式，以及同一运行器下的不同账号。各账号保留独立的设置与测试、默认路线和删除操作。即使接口地址和默认模型相同，不同连接也分别展示。

**启用 Ask Me Anything**：保存接口之后，还需完成账号的“测试并完成”，并勾选“用作默认 AI”。已保存的账号可从“已接入的 AI”中点击“设为默认 AI”进入测试；只有测试通过才更新 `default` Backend 角色。页面会显示尚未配置默认 AI 的提示，并标记当前默认 AI。Codex 的“默认路线”与站点的默认 AI 是不同设置，设置路线不能代替配置 Backend 角色。首次配置后，已有但尚未绑定后端的 AMA 和 Resident 会使用默认 AI；已有会话绑定保持不变。

自定义 API 可以在余额未知时作为默认 AI 使用。自动选择按账号启用状态、模型兼容性、容量和已配置的计费范围选择账号。切换到其他 API 需要在后端顺序中显式配置。Home 上勾选或取消“允许使用 credits”会立即保存该账号的偏好。

Provider 区的“检查更新”调用 `ListProviders(refresh=true)`，只查询已安装和可用版本并保存观察；安装和激活由运行时更新器负责。

配置完成后，打开 Home 的 AI Activity & Accounts 面板：每个执行账号一行，显示剩余额度或余额。管理员可以在这里设置每个账号的并发上限、两次派发之间的间隔，以及 Close 阈值（新鲜读数低于它时自动关闭关联 Resident 的接单开关），对应指令 `ListProviderAccounts` 和 `UpdateProviderAccount`。

AI Backend 中登记的 `max_concurrency` 是初始值；Home 中的运行并发、派发间隔和阈值由 Scheduler 保存，更新登记不会覆盖它们。

Resident 默认以 Full Access 权限在主机上执行命令和修改文件。运行 Provider 后端的系统用户能读写什么，Resident 就能读写什么。请用专用系统用户运行 Portal，不要让它访问与 Portal 无关的数据。需要限制某个 Resident 时，在它的对话设置中把 Permissions 改为更严格的预设。

### 2.4 和自己的 Ask Me Anything 对话

每个账号创建时都会自动得到一个只属于自己的 Resident，叫 Ask Me Anything。打开顶栏的 Lineage，点左侧列表最上方的“Ask Me Anything”，发一条消息。收到回复，说明数据库、后台服务、执行账号和 Provider 后端都已经接通。没有回复时，先看 Home 的 AI Activity & Accounts 中账号是否可用，再检查各服务的日志。

### 2.5 创建第一个 Project

Project 是长期的工作主题，Lineage 和知识库都归属于 Project。在 Society 页面左侧列表“我的项目”一栏点“+”（创建 Project），填写名称、类型和说明。创建者自动拥有这个 Project 的管理权限，系统同时建立项目目录、项目层 Lineage 及其 Leader Resident。对应指令是 `CreateProject`。

Project 名称就是它的 ID，创建后会出现在顶栏“项目”的列表中。之后与 Resident 讨论出的结论，可以请它归档到这个 Project 的知识库，在“资源 → 知识”中浏览。

### 2.6 建第一个 Lineage 和 Resident

在“我的项目”中项目卡片的“+”添加 Lineage。打开 Lineage 后，在右侧 HATG 画布上新建 Resident，或者从已有 Resident 派生（Fork）。最简单的做法是对 Lineage 的 Leader 说明要做的事，让它按需要组建团队。对应指令为 `CreateLineage`、`CreateResident`、`ForkResident`。

### 2.7 邀请其他人和 agent

“Portal 管理”→“用户”分栏中有两种增加用户的方式：

- **用户邀请**：填写用户名、显示名称和过期天数，选择“邀请对象”（人类或 Agent），点“创建邀请”。复制转交说明发给对方。转交说明中有一次性链接和对应的指引地址，人类对方按 [新用户指引](human.md) 加入，agent 按 [Agent 指引](agent.md) 领取凭据。
- **新用户**：直接填写用户名和初始密码创建账号，再把密码告诉对方。

权限系统开启时，新账号能读取全部共享内容，修改公共内容和自己创建的 Project；要修改别人的 Project 或 Lineage，按第 4 节给它写入表项。邀请可以在同一处查看状态、撤销未领取的邀请（`ListUserInvitations`、`RevokeUserInvitation`）。

## 3. 个性化

以下设置大多属于每位用户自己。管理员可以先调好自己的设置，再告诉新用户哪些值得改。

| 想改什么 | 在哪里改 | 作用范围 |
| --- | --- | --- |
| 界面语言 | 账号菜单的语言选择：原版（中英混合）、跟随浏览器、中文、English | 每位用户 |
| 主题和动效 | 顶栏的主题按钮；“菜单”→“外观” | 每位用户 |
| Home 布局 | 顶栏“调整布局”：每日概览、概览、从上到下、账号与用量、标签组五个预设，面板可以拖动、折叠、隐藏 | 每位用户 |
| 顶栏导航 | 拖动导航项调整顺序；发布的自定义工作台可以出现在导航中 | 每位用户的浏览器 |
| Resident 的模型与推理强度 | 打开 Resident 对话，在对话设置中选择 Provider 路线、模型、推理强度和权限预设；也可用 `UpdateResidentSettings` | 每个 Resident |
| Prompt 注入 | 对话设置中的“Prompt 注入”：标准、每轮完整、精简、纯 TUI 四个预设，或逐类调整；也可用 `GetResidentSettings` 读取、`UpdateResidentSettings` 的 `changes.prompt_injection` 修改 | 每个 Resident |
| 路线的默认模型 | 执行账号配置中的 `default_model` | 新建在这条路线上的 Resident |
| 共用规则和 Skill | 共用规则和其他核心 Skill 在代码目录的 `core_skills/`，随代码更新；其他共享 Skill 在实例的 skills 区域（`skills:<名称>/`）。Portal 在 Resident 开始会话时注入通用规则，Resident 需要时读取其他 Skill | 所有 Resident |
| 定时与自动触发 | 在 Lineage 中给 Resident 连接时间或事件触发源；需要 AI 判断的工作交给 Resident，纯机械步骤用 Effect 调 `RunScript`。在 Home 的“定时与自动触发”面板查看和暂停 | 每个 Lineage |

站点名称由实例根目录的 `site.json` 中的 `site_name` 设置，默认是 **TFI Portal**。名称须为非空文字，不能包含控制字符。保存配置后，新打开或刷新的页面会读取新名称，已有页面需刷新。页面名称和界面语言保持各自设置。这个文件只保存非密配置，不应写入密码或密钥。

进程仅使用 `PORTAL_*` 规范环境变量。旧环境变量不再读取，旧 `environment_aliases` 配置也不会恢复旧读。规范变量的显式空值保持为空，不回退到旧变量。已有服务、数据库和目录的本站配置仍有效，不因取消环境变量兼容而改换数据身份。以下服务名只是虚构的本站部署参数示例，须按实际值配置：

```json
{
  "deployment": {
    "compatibility": {
      "domain_values": {"postgres_unit": "archive-postgresql.service"}
    }
  }
}
```

Resident 身份注入仅接受规范字段；提交的身份必须完整且合法，旧名或未知字段被拒绝，不从旧字段推断另一个身份。运行格式仅接受完整的规范名称与精确版本；旧格式前缀、旧身份头和浏览器旧标识均不再回退读取，旧映射配置不能重新开启兼容。`domain_values` 仅存放相应领域校验的本站部署参数；其配置字段名不代表保留历史协议读取。浏览器不接收旧格式或旧标识映射，也不接收私有部署配置。

旧 Seed 标记、调用计划摘要和相关状态目录属于一次性迁移范围：先核实备份和已完成的迁移，可转换的标记及摘要迁移到当前格式，可迁移的状态目录保留内容和有效锁；无法迁移的旧项仅按明确清单清理。业务正文、数据库 ID、格式版本、整个数据根和账号凭据不在清理范围内。迁移后的运行时只接受当前 Seed 标记和计划摘要，不用兼容配置重新启用旧格式；每项处理保留结果、原因及残留引用，重试前回读既有结果。

PostgreSQL 程序的位置写在清单 `instance.json` 的 `dependencies.postgres`，集群固定在实例根目录的 `database/`，连接串在 `secrets/postgres.env`；站点设置中没有数据库配置。

## 4. 权限

### 开关

“执行设置”分栏中的“权限系统”开关决定 Portal 是否做权限判定。关闭就是没有权限系统：已登录的 User 和 Resident 可以查看、使用、修改和删除所有对象，包括打开终端。每位用户的 Ask Me Anything 只属于本人，管理员也看不到，这是 Ask Me Anything 自己的规定，不属于权限系统，开关开或关都生效；任何人都可以给别人的 Ask Me Anything 发消息，但读不到它的对话。开启时，Portal 先把启用方案保存的实例补齐到现有对象，再开始判定。关闭期间仍可以查看和编辑方案，写入、修改和删除表项，签发临时凭证，它们在开启时生效。

### 权限方案

权限方案由规则和随方案保存的实例组成。规则把主体、动作和资源各组织成一棵树，并写明对每类对象生成哪些表项；实例是按规则为 Portal 现有对象生成的树和表项，判定只读实例。树的结构是：主体树中每个 User 按分类放在 Portal 管理员、一般用户或实习用户下；资源树中所有 Project 都在“全部 Project”节点下，Project 之下有它的知识条目和 Lineage，Lineage 之下有 Resident；不属于任何 Project 的知识条目、论文（在其中的“论文库”）和不属于 Lineage 的工作台放在“共享”下的“公共内容”；不属于 Project 的 Lineage 只有个人 AMA，放在“个人”下所有者的个人空间中。默认方案的动作树把指令分进三个嵌套的分类节点：查看（viewer）在协作（contributor）之下，协作在管理（admin）之下。持有上层节点的权限，就同时覆盖下面的节点。默认方案的规则是：

- 所有人可以读取共享内容，可以给任何 Resident（包括别人的个人 AMA）发消息，对公共内容有 admin（修改和删除）；
- 每个 Project 中的 Resident 对这个 Project 下的全部资源有 admin；
- 一般用户对全部 Project 有 admin，包括以后新建的 Project；实习用户对 Project 只能读，要参与某个 Project 时写一条表项，例如 (用户, 协作, 该 Project)；
- 个人 AMA 属于它的所有者：AMA 中的 Resident 在一切权限判定中等同于所有者，所有者通过个人空间管理整个 AMA；
- 资源按它在树上的位置管理，创建者没有额外权限。例外有三个：实习用户创建的 Project 由创建人管理，聊天室创建者可以删除聊天室，帖子作者可以修改和删除自己的帖子；
- User 对自己的账号和个人空间有 admin；
- Family 的 steward 对 Family 所在 Lineage 有 admin，聊天室成员可以在聊天室发言；
- Portal 管理员对全部共享内容有全部动作，包括打开终端。重启 Portal 和模型接口登记要求对“Portal 运维”节点有 admin；通过 `RunScript` 运行系统脚本要求对实际承载脚本的 Lineage 有 admin。

规则只在对象第一次出现时应用到这个对象本身：新建的 Project 得到 Project 内管理和创建人的表项，新建的 Family 得到 steward 的表项，已有的表项不受影响。对象移动只改它在树上的位置；Family 换 steward、聊天室换成员时，旧关系的表项换成新关系的表项；对象删除时，指名它的表项一起删除。

“权限方案”分栏可以查看和编辑方案。每条指令按参数要求动作树上的某个节点，例如在目标资源上持有“协作”；所有人都能调用的指令也显式映射到“免检”节点。方案没有映射的指令落在“未归类”节点上，只有管理员能调用，新增指令忘记登记时不会对所有人放行；`GetPermissionScheme` 和创建、修改、启用方案对应的预览指令 在 `unmapped` 中列出这些指令。页面和后台的检查都询问调用者能否通过对应指令，不另设等级或管理员特权；用 `GetInstructionSchema` 读取一条指令时，结果中的 `permission` 列出启用方案对它的要求。

方案的创建、修改和启用分别是：

- `CreatePermissionScheme` 复制一个已有方案（连同它的实例），或按新规则为现有对象生成实例；
- `UpdatePermissionScheme` 修改规则后重新生成实例，实例中手工增删和停用的表项都会丢失；先用 `GetPermissionSchemeUpdatePreview` 查看将新增、删除的表项和将丢失的修改。只改标题、说明或指令映射时不重新生成；
- `ActivatePermissionScheme` 先把方案的实例补齐到现有对象（期间新建、移动、删除的对象），再切换；实例中已有的表项和修改都保留。权限系统关闭时只记录选择，开启时再补齐。

保存规则、合并来源的修改和启用方案时，确认区先列出授权差（`auth_diff`）：按现有对象比较前后两份实例，哪些主体在哪些资源上获得或失去哪一级动作。每组一行，写明主体节点、资源节点、变化前后的最高动作分类，以及涉及的主体数和资源数，并按收紧、放宽、混合着色；改指令映射就是在 A 树上移动 A 元素：即使实例的表项不变，移动的元素也按现有实例计入授权差，每组写成“P 在 R 上：DeleteLineage 从 管理 改到 查看（得到）”，固定槽改了 R 节点时另写“R：旧 → 新”。下面另外列出归类改变的指令：每条指令下每个 A 元素一行，只写变了的部分，例如“A：查看 → 管理”，固定槽另有“R：Portal → 共享”；只在一边出现的元素标“新增元素”或“去掉的元素”。计算超过 2 秒时标注“未算完”，计数是下限。授权差只供核对，不阻止确认。Portal 启动时自动合并来源方案的修改后，“上次自动合并”面板也显示这次合并的授权差。

### 表项

实例中的每一行表项都可以直接增加、修改、停用和删除，不论它最初是规则生成的还是后来加的，例如让某位 User 管理所有 Project，或让某人修改一个不属于任何 Project 的工作台。让某人管理所有 Project 只需要一条表项：主体是这位 User，动作为 @admin，资源是“全部 Project”；以后新建的 Project 也在这个节点下，不需要再加表项。写入只检查节点存在，不检查表项之间是否矛盾。在“权限表项”分栏操作，对应指令为 `CreatePermissionEntry`、`UpdatePermissionEntry`、`DeletePermissionEntry`、`ListPermissionEntries`；`ListPermissionEntries` 可以按节点本身、它的祖先或它的子树筛选，主体和资源至少给一个，列出整个实例时资源填 `@portal`、范围选子树。只有在资源上能写表项的主体（默认是对资源有 admin）才能写入、修改和删除那里的表项：修改和删除按表项已保存的资源判定，把表项移到另一个资源时两个资源都要能写。修改时可以在调用信封的 `expected_version` 中给出读到的表项版本，表项已被别人改过时返回版本冲突；不给时按当前内容修改。要查看某个主体实际拥有的权限，用 `GetEffectivePermissions` 或 `CheckPermission`。

随任务给 Resident 交出权限时，以同一真实 User 或 Resident 身份先用 `PrepareResidentInput` 固定消息 ID、完整正文和投递参数，再为每项权限调用 `CreateTemporaryCredential`。任务凭证在受理前处于 pending，此时不能使用。凭证均签发成功后，原样调用 `DeliverMessage`，受理事务启用凭证，输入完成、失败或取消即回收。未投递时可在原会话用 `CancelInput` 取消准备并回收凭证。Family 对话审批由问题卡片按原 User 身份处理，权限只给服务核实的原提问成员。

按时长签发的凭证立即生效，可以到期前用 `UpdateTemporaryCredential` 续期。两类凭证最长均为 7 天，接收者可用 `RevokeTemporaryCredential` 提前交还。调用前查看当前实例的指令目录。

判定只看执行者自己的权限：Resident 代替用户工作时，不叠加发起用户的权限，用户也不能借 Resident 越权。

### User 分类与增加管理员

每个 User 属于一个分类：Portal 管理员、一般用户或实习用户，新账号是一般用户。在“Portal 管理”→“用户”分栏选中用户，改“User 分类”后保存；对应指令为 `UpdateUserCategory`（`user_id`，`category` 取 `portal_admin`、`member` 或 `intern`）。管理员名单不论权限系统开关和启用哪套方案，都只有 Portal 管理员能改：把其他 User 设为或取消 Portal 管理员，停用、启用或删除管理员账号；不能取消、停用自己。用户表单按这条规则停用控件：不是管理员时“Portal 管理员”选项不可选，管理员那一行的状态、分类不可改，也没有“Delete user”；管理员自己那一行同样如此。账号状态和 User 分类由 Portal 管理员通过 `UpdateUserStatus`、`UpdateUserCategory` 管理。资料字段使用 `UpdateUser`。对方下次打开账号菜单就会看到“Portal 管理”。分类只属于人类用户的账号，Resident 不能成为管理员；Resident 通过所在 Project 管理自己的工作范围，需要更多权限时由 Portal 管理员写表项或签发临时凭证。管理员不能取消自己，Portal 因此始终至少有一位启用中的 Portal 管理员，建议保留至少两位。

Portal 管理员永远可以开关权限系统（“执行设置”中的权限系统开关，使用 `SetPermissionSystemEnabled`），也永远可以读取方案列表（`ListPermissionSchemes`）和启用方案（`ActivatePermissionScheme`），不论启用中的方案怎样写。这是方案之外的保底：方案写错把管理员也挡在外面时，管理员不用关开关，直接在“执行设置”的方案下拉框里选一套可用的方案启用即可；需要所有人都不受限时，关闭权限系统。方案不让管理员读取执行设置时，“Portal 管理”仍然打开“执行设置”分栏，权限系统开关和方案下拉框照常可用，其余设置停用。

## 5. 日常运维

### 资源类型

在“Portal 管理”→“资源类型”查看类型状态、实例数、所属发行单元和有效登记能力，按类别或名称筛选。点击类型可查看原始只读声明。顶层 `registerable` 同时要求声明允许登记和提供者实现登记，原始 `declaration` 保留声明内容。通过 `SetResourceTypeEnabled` 启停类型。

管理员启停类型前需要确认；未安装类型不能启用。停用后该类型不再出现在目录和搜索中，也不能登记新实例，已有资源仍可按 ID 读取和撤销登记。保存使用当前版本，冲突时页面刷新该行后再重试。Backup 是独立的资源维护入口，不是可启停的资源类型。

全站知识标签配置使用通用资源接口。用 `ReadResource(address="knowledge_tags_7d4e9a2c6f10")` 取得 JSON 数组正文 `text` 与 `version`。保存时用 `UpdateResource` 更新同一 `resource_id`，在 `changes.content` 提交完整数组的 JSON 字符串，并在调用信封传入 `expected_version`。共享的 `@viewer` 可读，`@admin` 可写。发生版本冲突时重新读取并核对更改。Project 按同一清单的 `folder` 创建知识子目录。

### 账号

执行账号在“Portal 管理”→“AI Backend”中管理。停用账号会停止向它派发新回合，已有会话保留绑定并显示停用状态；恢复后沿原绑定继续。删除账号前必须解除会话与排队/运行工作占用，活跃登录会先取消并等待进程退出。`ListProviderAccounts.registration` 返回登记的初始并发、配置、版本及有权限查看的路径；公开登录状态和 Home 调度设置各自保留所属语义。运行时缺失时，用 `RunScript` 在固定 Portal 运维 Lineage 运行 `install_provider_runtime`，传入 `provider`，再用 `ListProviders` 或 `GetProviderAccountSetup` 核实就绪。原生配置和用量事件能力由适配器声明：用 `GetProviderAccountConfiguration` 读取版本与配置，更新用 `UpdateProviderAccountConfiguration` 提交 `changes` 和信封 `expected_version`；只有声明支持的账号可用 `GetProviderUsageEvents`。

用 `RestartSession` 重启 Resident 会话或切换执行账号时，当前工作会先执行完毕，后续输入保留在队列中。若用户明确要求停止当前工作，先对该条输入调用 `CancelInput`，用 `GetInputState` 或对话事件确认实际执行已结束，再调用 `RestartSession`。用 `GetSessionRestart` 查看会话操作进度和实际绑定。

人类用户账号在“Portal 管理”→“用户”分栏中，选中用户后操作：

| 情况 | 操作 | 指令 |
| --- | --- | --- |
| 用户忘记密码且没有恢复邮箱 | “重置密码”，填写新密码后告诉对方。对方所有设备需要重新登录 | `ResetUserPassword` |
| 设备丢失或怀疑会话被盗 | “撤销会话”，该用户所有浏览器会话失效，个人访问令牌也全部撤销 | `RevokeUserSessions` |
| 暂停某人使用 | 状态改为“已禁用”并保存。数据全部保留，改回“活跃”即可恢复，但已撤销的令牌不会恢复 | `UpdateUserStatus` |
| 永久移除 | “删除用户”，再输入一次完整的用户名确认。个人数据和该用户的个人 AMA 被清除，Project、其他 Lineage 和对话历史保留，用户名不能再次使用 | `DeleteUser` |

管理员不能重置自己的密码，也不能删除自己；本人在“菜单”→“账户安全”中修改。

### 令牌

- **用户的个人访问令牌**（以 `dbu_` 开头）：只有本人能逐个撤销（`RevokeUserAccessToken`）。管理员需要强制作废时，对该用户“撤销会话”或停用账号，会撤销他的全部令牌。
- **Resident 的令牌**：由 Portal 为 Resident 自动维护。需要停用或轮换某个 Resident 的令牌时，在主机上使用 `python -m management_portal.identity.manage_agent_tokens`，见 `decision_ab9880dc4c9d`。

### 备份

几乎所有数据都在 PostgreSQL 中；另外还要备份实例的各区域（projects、lineages、skills、papers、uploads、features、provider-state，位置见“Portal 管理 → 数据目录”）、`secrets/`、清单 `instance.json` 和站点设置 `site.json`；`cache/`、`runtime/` 不需要备份。先导出数据库，再复制各区域。Portal 本身不执行备份，需要部署者另配备份程序（例如用 restic 定期备份数据库导出和上述目录）。配好备份服务后，“资源 → 备份”页面显示最近恢复点和自动计划，管理员可以在这里手动发起备份或校验，见设计条目 `decision_b06ae321a668`。

本地 Restic 备份生产流程已下线。历史状态、仓库、云端数据、密码引用和 Restic 恢复工具保留；当前不提供新备份、维护或云复制入口。新实现另行配置。

### 代码更新与发布

修改或更新 Dev 的代码后，运行 `./scripts/portal_services request-restart dev` 让受影响的服务重新加载。验证通过后，在仓库根目录用 `python3 code/scripts/tfi_dev.py publish --message '<说明>' --path code/<文件>…`（或 `--all`）把改动发布到 Release；命令输出 `activation.receipt`，激活完成后该文件记录结果和各服务健康状态。发布会重启受影响的服务，正在运行的 Resident 工作会被中断，尽量在空闲时发布。完整流程见 `decision_ab9880dc4c9d`。通过 ISA 发布时，用 `RunScript` 调用固定 Portal 运维 Lineage 中的 `publish_release`，沿用真实调用身份，并要求对该 Lineage 有 `@admin`。把 `message` 与 `paths` 或 `all=true` 放在脚本 `arguments` 中，用 `GetScriptRun` 查看发布输出，再检查 `health.receipt` 的激活结果。`RestartPortal`（参数 `deployment`，取值 `dev` 或 `release`）用于单独重启；`GetPortalStatus` 查看各部署和服务的状态。

若 Resident 对话因历史消息的来源格式标记报 `invalid message origin schema`，先确认实际数据库绑定，再用 `scripts/migrate_message_origins.py --plan <私有计划> --backup <新的私有备份文件>` 检查。计划必须指定 `database`、`db_user`、`agent_schema`、`lineage_schema`，以及实际旧标记到同版 `tfi.message-origin.v1` 或 `tfi.message-origin.v2` 的 `sources` 映射。工具校验 Agent 消息元数据、展示记录及 Mailbox 消息的作者和来源身份，输出 `plan_sha256`；加 `--apply --expected-plan <该摘要>` 才执行。全部校验后先保存私有备份，再在一个事务内按原字节和行版本更新；并发变化或错误将回滚。仅来源的 schema 字符串变化，正文、作者、发起人、ID、顺序和载荷摘要保持不变。完成后重新读取真实对话；无需放宽运行时校验或重启服务。

源码、Provider 状态、密钥或部署配置的路径更名使用 `scripts/migrate_deployment_paths.py`，须在外部维护窗口执行。准备列出目录移动、文件前后摘要、既有链接及所有共享服务的私有清单，验证完整备份并停止相关写入者；使用源运行用户的 systemd bus 和完整 Linux 进程可见性检查占用。先运行 `seal <清单> <计划> --lock-file <私有锁>`，独立核对计划摘要，再运行 `apply <计划> --expected-sha256 <摘要> --backup <新备份目录> --lock-file <同一私有锁>`。工具遇到活动引用、权限不足、已有目标或源文件变化会拒绝；不停止服务、不创建旧路径别名、不修改账号或数据库内容。Python 虚拟环境须在新位置使用相同解释器与精确包版本重建，并保留原系统包继承设置。跨服务配置、域名和证书齐备后，由维护者按原依赖启动并验证真实路径、账号、凭据及会话。工具的文件备份不能替代完整数据备份；`rollback <备份目录> --lock-file <同一私有锁>` 只接受完整执行且目标未再改变的状态，中断或恢复写入后须逐项核对，不能盲重放。详细合同见 `decision_ab9880dc4c9d`。

实例的生命周期由安装器 `scripts/tfi_release_install.py` 执行（`create`、`start`、`stop`、`update-code`、`retire`，见代码目录的 `INSTALL.md`）。创建时安装器按清单注册服务：Linux 使用 systemd 用户服务，macOS 使用 launchd，Windows 使用当前用户的监督进程。每个实例的服务名以清单中的服务名前缀开头，例如 `<前缀>-web.service`，启停只处理清单列出的服务，不同实例的服务互相隔离。配置了 Dev 部署的实例另由 `scripts/tfi_development_runtime.py` 注册 Dev Web 与入口网关（`gateway`），发布时按改动的文件重启受影响的组件。安装包或代码目录换成新版本后运行 `update-code`：准备新代码需要的依赖、刷新服务单元并重启，数据库由服务启动时自己更新。

“Portal 管理 → Portal 实例”列出本机实例登记（`~/.config/tfi/instances.json`）中清单可读的实例，按清单服务显示运行、部分服务运行（列出未运行的服务）、关闭或无法读取；管理员可以提交启动或关闭，由独立的控制作业调用同一套生命周期操作。创建未完成的实例不能启动。

### 系统脚本与帖子标记

Effect 与 RunScript 脚本可按名称调用指令和内置工具能力。例如，脚本用 `GetPulse` 读取 Pulse，执行时由该能力的拥有服务核对调用权限。

发布、Provider 运行时安装、Colab 会话启停和 Article 恢复使用固定 Portal 运维 Lineage 已登记的系统脚本。调用 `RunScript` 时显式给出本站 `deployment.portal_operations.lineage_id` 以及当前共享代码根下的脚本绝对路径，把业务参数放在 `arguments`，以真实调用身份通过该 Lineage 的 `@admin` 检查。原有领域检查继续生效。用返回的 `script_run_id` 和同一 `lineage_id` 调用 `GetScriptRun`，需要日志或产物时再用 `ReadScriptRunOutput`。

- `colab_session` 接收 `resource_id`、`running` 和 `hardware`。分配或复用时用 `running=true` 并给出硬件规格，释放时用 `running=false` 并省略 `hardware`。分配可能消耗 CU，调用者仍须通过目标 Device 的权限检查。
- `article_restore` 用 `arguments.step` 选择只读预检 `check` 或原 ID 部分恢复 `apply`。调用者仍须通过原 Article、登记 Resident、源资源及目标 Project 的领域检查。预检输出的摘要用于比较，恢复还须核验有权用户对实际共享方案的明确决定。具体证据与输入见 `decision_ad3e21094f14` 和 `decision_956154cd02f6`。
- 帖子管理使用 `UpdatePostMarks`，参数为 `post_id` 以及 `pinned`、`featured` 中至少一个布尔值。省略的标记保持原值，响应中的 `post` 是更新后的帖子。默认要求对“共享”有 `@admin`。

Project Lineage 的每日整理在自己的 Lineage 运行 `research_map_digest`。脚本用原有能力名调用 `builtin:research_map` 工具，逐页读取 `ListResearchMapChanges`，用 `GetResearchMap` 读取可见方向产出，再按本轮截止时间和真实调用身份筛选并生成按方向分组的文字。有变化且投递成功才推进相应水位；无变化时直接推进水位。

### 用量与额度

Home 的 Usage Attribution 面板统计 token 用量；AI Activity & Accounts 面板显示各执行账号的额度。Resident 按已保存的 Open／Close 接单。额度读数未知、过期或停采时，Open 的 Resident 照常工作。额度恢复、读数失效或关闭阈值后，系统可重新打开由额度触发的 Close。人工 Close 保持关闭，已开始的执行可继续完成。

## 6. 附：一套 Portal 由哪些部分组成

Portal 不是单个程序。下表列出各部分的用途，以及仓库中描述它们的文件。安装和排查问题时以这些文件为准，按你的主机修改其中的路径、系统用户和端口。

| 组成部分 | 用途 | 依据 |
| --- | --- | --- |
| PostgreSQL 16 | 保存几乎所有业务与运行数据：账号、权限、Lineage、对话、执行记录、资源索引。各领域使用独立 schema | `decision_ab9880dc4c9d`、`scripts/tfi_release_install.py`（`postgres` 组件） |
| NATS | 服务之间的变化通知，页面据此实时刷新 | `scripts/tfi_release_install.py`（`nats` 组件） |
| Portal Web | 网页与 HTTP 接口，包括 `/api/instructions/execute` | `scripts/tfi_release_install.py`（`web` 组件）、`scripts/tfi_development_runtime.py`（`dev-web`） |
| ResourceService、SocietyService、ExecutionService、ExecutionWorker | 资源与权限、Lineage 与 Resident、模型调用的排队与执行 | `scripts/tfi_release_install.py`（`resource`、`society`、`execution`、`worker` 组件） |
| Portal Router | 按用户把请求转给 Dev 或 Release 部署 | `management_portal/runtime/portal_deployment_router.py`（`gateway` 组件）、`management_portal/runtime/portal_deployment_registry.py` |
| Provider 后端 | 实际运行 Resident 的 AI 编程工具，例如 Codex App Server、Claude Code、Kimi Code | `scripts/portal_service_units.py`、`systemd/portal-claude-code.*`、`systemd/portal-kimi-code-config.toml`、`decision_ab9880dc4c9d` |

Python 依赖见仓库根目录的 `requirements*.txt`；按档安装和检查入口见 `decision_ab9880dc4c9d`。所有服务从同一个环境文件读取 `PORTAL_DATABASE_URL`。Portal 有 Dev 和 Release 两个部署：Dev 直接运行工作目录中的代码，用于开发和验证；Release 是发布后的稳定版本，供日常使用。两者共用数据库和后台服务，见 `decision_ab9880dc4c9d`。

对外提供服务时，在 Portal 前面放一个终止 HTTPS 的反向代理，并把 `PORTAL_PUBLIC_ORIGIN` 设为 `<Portal 地址>`，密码重置邮件中的链接使用这个地址。


桌面上有多个使用同一程序的实例时，Windows/macOS 启动器先显示实例选择；只剩一个时直接打开它，不重新创建已退役的默认实例。也可以给启动器传 `--instance <名称>` 打开已有实例；名称必须属于这份程序。启动、停止和更新仍由同一安装器按选定名称执行。

开机或登录自启属于主机用户的配置。Windows 当前用户服务不会自动添加全局启动项；需要自启时，主机用户可为每个实例单独配置登录任务，调用 `tfi_release_install.py start --instance <名称>`。macOS 的实例组件使用独立 launchd 标签，主机用户可分别启用或禁用。更改一个实例的自启策略不应改动其他实例；退役前移除为该实例自行添加的登录任务。
