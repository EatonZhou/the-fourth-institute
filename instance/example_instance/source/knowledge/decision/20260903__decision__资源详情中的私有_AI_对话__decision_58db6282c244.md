---
kb_id: decision_58db6282c244
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 9
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-30T04:31:32Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 8
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/article/static/article_workspace.js
  - /opt/tfi/the-fourth-institute-dev/code/knowledge_board_lan/knowledge_board.html
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/http_knowledge.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/resource_lineages.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/views/discussion_residents.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/knowledge_item_chat_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/serve_management_portal.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/web/test_knowledge_item_chat_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/web/test_knowledge_http_workflow.py
  related:
  - decision_6591e7793116
  - decision_f560803947c6
  - decision_3ece26686464
  - decision_c524c775e0be
  supersedes: []
  derived_from: []
---
# 资源详情中的私有 AI 对话

Knowledge 条目详情、Article 工作区和 Repo 开发页都有一个 Chat 面板：用户可以让一个 Resident 围绕当前资源和自己单独讨论，例如解释内容、提出修改建议、查找关联条目。每位用户的对话只属于他自己。

本 Design 说明私有对话的 Resident 从哪里来、发送时带上什么上下文。Chat 面板的通用界面与发送协议见 decision_f560803947c6。

## 核心概念

- **资源**：当前打开的 Knowledge 条目、Article、Repo 或其他提供资源讨论的详情页对象，用它的根资源 ID 识别（例如 `decision_*`、`article_*`）。
- **私有对话 Resident**：为“一位用户、一个资源”准备的 Resident。同一位用户再次打开同一资源，回到同一个 Resident 和同一段对话；另一位用户打开同一资源，得到他自己的 Resident。只有用户本人能看到自己的对话历史。
- **资源对话 Lineage**：私有对话 Resident 所属的 Lineage，由 Portal 应用目标配置 `application_targets` 的 `resource_chat:<页面类型>` 指定，页面类型为 `knowledge`、`article`、`repo`、`skill`、`experiment` 或 `device`。每种页面类型的对话 Resident 都集中在对应的 Lineage 中。

## 面板

Chat 面板包含私有对话历史、输入框、附件、发送、停止、刷新、运行设置和斜杠命令。Knowledge 详情页右侧只有这一个面板，占满右栏高度；窄屏时它是详情的“对话”分区。

## 私有对话

**用户第一次在 Chat 面板中发送消息时，Portal 为“这位用户、这个资源”创建私有对话 Resident；之后的消息都发给同一个 Resident。**

- **读取**：打开面板时，页面读取对话状态（`GET /knowledge/api/item-chat?kb_id=<资源 ID>`），要求当前用户对该资源至少有 viewer 权限。还没有发过消息时，Resident 尚不存在，面板显示空对话。只打开面板不会创建 Resident。
- **发送前准备**：每次发送前，页面调用 `POST /knowledge/api/item-chat/prepare`，要求 contributor 权限，消息内容不能为空。服务通过 ResourceService 以当前用户的身份重新读取资源，确认资源仍然存在且 ID 一致，然后找到或创建私有对话 Resident，返回对话状态和本次的初始上下文。
- **本次上下文**：包含资源 ID、标题、资源路径，以及本次选择的 Project 的当前背景。每次发送都执行 prepare，并将返回的上下文附在本条消息中，包括已存在 Resident 和已有历史的对话。Resident 需要正文时通过正式资源入口按权限读取当前内容。
- **发送**：消息通过 Portal 统一的 Chat 发送流程投递给 Resident（`DeliverMessage`），附件、资源引用和斜杠命令都按统一规则处理。附件保存在该 Resident 的工作区中；消息中显式引用的 Skill、Resident 或资源在发送前按当前用户的权限解析，无法解析或无权访问的引用不会以其他身份读取。
- **运行设置**：Resident 存在后，面板可以用 `UpdateResidentSettings` 修改它的模型和推理强度等设置。
- **图片读取**：对话中的图片通过 `GET /knowledge/api/item-chat/attachment-image?path=<路径>` 读取，路径必须位于 Resident 的图片存储目录内，并通过当前用户的工作区可见性检查。

对话 Resident 的身份键为 `resource-chat:<用户>:<资源 ID>`，这些键只用于找到同一个 Resident，不代表任何权限。

## 项目协作关联与背景

资源的正式 Project 关系和“用户—资源—Resident”绑定共同确定协作关联。资源加入项目后，该用户已经创建的资源讨论自动出现在项目页的“我的资源讨论”中；资源移出项目、被删除或用户失去访问权限后，该入口消失。读取列表不创建 Resident，不保存另一份成员名单；Resident、历史与原 Lineage 保持不变。

每次读取和发送准备，都以当前登录用户通过 ResourceService 检查资源及 Project。只有一个可读 Project 时默认使用它；有多个时显示“讨论背景项目”选择器，发送前必须选择一个项目或“仅当前资源”（`@none`）。没有可读 Project 时仍可按原资源权限讨论当前资源。已选项目被解除关联、删除或撤权时，准备失败，刷新后重新选择，不使用旧背景或静默切到其他项目。

背景含 Project 名称、说明、`summary.md` 的有界正文，以及最多 30 条当前可读且仍属于该项目的资源 ID、类型、标题。说明最多 1000 字符，Summary 最多 6000 字符；索引明确标注上限，细节按需读取。索引只提供候选，正式资源解析重新确认关系和权限；发出背景前再次检查项目访问及当前资源关联。不合并多个项目的知识，不缓存旧授权。

协作关联不产生权限凭证，也不改变组织归属。项目角色继续沿现有权限系统决定访问；能读单篇文章不意味着能读其项目。用户选择的、已按其权限读取的背景作为本次资料随消息提交；Resident 后续工具读取仍使用自己的实际权限，缺权限时走正式授权。后台读取或准备失败时阻止此次发送，不能用 GET 的旧状态替代 prepare 的结果。

项目关联不会公开个人对话、附件或草稿。项目列表只返回当前用户自己的既有讨论标识和资源入口，不读取聊天正文或其他用户绑定。公共协作结论由用户明确写入项目知识或资源正文；项目页原有的公共 Project Resident 对话保持独立。

## 组件

| 组件 | 位置 | 职责 |
| --- | --- | --- |
| Knowledge 详情页 | `knowledge_board_lan/knowledge_board.html`，`static/knowledge_board_chat.js` | Chat 面板 |
| Article 工作区 | `management_portal/features/article/static/article_workspace.js` | Chat 面板，使用同一套接口 |
| 私有对话后端 | `management_portal/web/knowledge_item_chat_backend.py` | 读取资源、找到或创建对话 Resident、生成对话状态与初始上下文 |
| 对话 Resident 解析 | `management_portal/web/views/discussion_residents.py`、`resource_lineages.py` | 通过 `application_targets` 的 `resource_chat:<页面类型>` 找到 Lineage，在其中找到或创建 Resident；目标解析仍校验调用者访问权限 |
| 项目协作投影 | `management_portal/web/project_resource_discussions.py` | 组合正式资源归属和用户私有绑定，生成当前项目背景与自己的讨论列表 |
| HTTP 路由 | `management_portal/web/http_knowledge.py` | 取得登录用户，检查 viewer / contributor 权限，转换错误码 |

```text
用户在 Chat 中发送
        ↓
prepare：确认 contributor → 以用户身份重新读取资源 → 找到或创建对话 Resident
        ↓
统一 Chat 发送流程（DeliverMessage）→ 私有对话 Resident
```

## 接口与错误

| 请求 | 作用 | 权限 |
| --- | --- | --- |
| `GET /knowledge/api/item-chat?kb_id=` | 读取私有对话状态 | viewer |
| `POST /knowledge/api/item-chat/prepare` | 发送前准备：`kb_id`、非空 `message`、可选 `project_id`；`purpose=settings` 仅准备设置，无须消息 | contributor |
| `GET /projects/api/discussions?project_id=&offset=` | 当前用户在项目中的既有资源讨论；每页 50 条 | 当前 Project、资源及 Resident 的读取权限 |
| `GET /knowledge/api/item-chat/attachment-image?path=` | 读取对话中的图片 | 图片路径与工作区可见性检查 |

状态和准备返回 `project_context={projects, selected_project_id, selection_required}`；GET 状态也接受可选 `project_id`。项目列表返回 `items、total、offset、limit`，只包含资源标识、类型、标题、入口、Resident 与 Lineage 标识。

缺少参数、发送内容为空或多项目未选择返回 400；无权访问返回 403；资源或对话不存在返回 404。

## 出错后怎样恢复

- ResourceService 读不到资源时，本次发送准备失败，不使用旧的资源信息。
- Resident 工作失败时，对话和已经发送的消息保留，用户可以重试。
