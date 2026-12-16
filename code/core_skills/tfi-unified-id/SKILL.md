---
name: tfi-unified-id
description: 创建、登记、查找或解析 TFI Portal 统一资源 ID 与内容地址时使用；收到资源地址时先解析实际对象。
metadata:
  id: skill_3b1feeb182a3
---

# TFI Portal 统一资源 ID

## 身份与地址

除 User、Project 等类型目录明确列出的例外，资源使用 `<type>_<12位小写十六进制码>`。类型键来自 `ListResourceTypes`，不自造前缀。ID 保持不变；资源身份只由 ID 承担，标题、目录、Provider session ID 和 Git commit 各有各的用途。

- Resident 使用 `resident_*`，Lineage 使用 `lineage_*`，Workspace 使用 `workspace_*`；Chatroom 是独立的 `chatroom_*`，不是 Resident。
- 普通知识条目使用 `kb_id`，TODO 使用 `id`。Skill 包的入口使用 `metadata.id`；项目知识目录里的单篇 Skill 文档按知识格式使用 `kb_id`，不把这两种存储形态混为一谈。
- Resident、Lineage、绑定和运行状态通过 SocietyService 的正式指令读写。PostgreSQL 保存结构化真值；Folder 中的文件、Provider 缓存与投影从它派生；身份迁移通过正式指令完成。
- 项目实际名称就是唯一的 Project ID。新建、登记和改名的目标名称须避开完整的统一资源 ID 格式，包括前缀尚未登记的情形。选名和历史项目的处理见 `${code_root}/core_skills/create-project/SKILL.md`。
- 用 `GetProject` 读取已登记的 Project ID 和路径。User 身份来自当前认证上下文，当前操作使用的就是这个身份。

内容地址由根 ID 加提供者支持的后缀组成，例如 `skill_<code>/file/SKILL.md` 或 `workspace_<code>/file/<相对路径>`。路径每一段分别按 UTF-8 URL 编码一次，斜杠分隔目录，地址停留在根 ID 之下；各资源支持的后缀不同，精确能力和地址以解析结果为准。

## 读取

1. 有 `hatg_instruction` 时使用当前 Resident 调用；没有时使用 `${code_root}/scripts/resident_hatg_instruction.py --resident-id <本人ID>`。首次调用先读对应 `GetInstructionSchema`。
2. 已知 ID 或嵌套地址用 `ResolveResource`，需要正文再用 `ReadResource`；类型、标题、状态、存在性和能力均以实际返回为准。解析元数据不代表已经读到正文。
3. 不知道 ID 时用 `SearchResources`，按类型、项目等条件缩小范围并处理分页。Resident 会话用 `GetConversation` / `ListMessages` 等专用接口，不从运行目录扒取历史。
4. 未找到、未部署、停用和无权限分别报告，不伪造地址或降级为其他身份。附加引用已解析时复用它的地址，不再根据标题猜路径。

Git Repo 是否支持提交地址由其 source kind 决定；发行的 `exported_tree` 是当前代码目录，不因为具有 Repo 身份就拥有 Git 历史。读取当前架构使用当前根描述符，不自行构造历史提交快照地址。

## 创建与修改

1. 读 `GetResourceType` 的 `installed`、`enabled`、`registerable`、`updatable`、`unregisterable` 和专用 `actions`。类型声明与运行能力分开判断。
2. 支持统一登记时用 `RegisterResource`，ID 由服务分配；fields 取该提供者支持的字段。Project、Resident、Lineage 等使用各自专用创建指令。
3. Skill 包由文件发现，不支持 `RegisterResource`。只在这类文件自带身份的创建流程中生成新 ID，并写入其正式身份字段。生成一个 ID 本身不会登记资源，也不会赋予访问权限。
4. 修改前读取内容和版本。按该提供者的更新契约提交 `UpdateResource` 或专用指令；支持版本检查时携带版本，冲突后重读并合并。各提供者的 CAS 参数各自不同，以其更新契约为准。
5. 撤销登记与删除文件的语义因类型而异，先核对 `GetResourceType`；只处理用户授权范围，不用全盘扫描替代单项操作。

Repo、Article、Workbench 的项目关联使用其提供者支持的字段；真实 Article 存储只登记为 Article。没有 Git 的目录按实际 Workspace 或 exported-tree 能力处理，不为登记擅自执行 git init。

## 本地地址工具

`./scripts/resource_id.py` 提供 ID 生成、语法校验和路径编码。执行前从当前实例上下文取得真实源码根并设置 `PORTAL_ROOT`，所有路径都来自该上下文。Resident 传本人身份（环境已注入时无需重复传入）：

```text
python3 <Skill目录>/scripts/resource_id.py --resident-id <本人ID> new skill
python3 <Skill目录>/scripts/resource_id.py --resident-id <本人ID> validate <地址>
python3 <Skill目录>/scripts/resource_id.py --resident-id <本人ID> encode-path <相对路径>
```

它通过当前身份读取类型目录；`validate` 只验证语法；对象是否存在、能否访问以 `ResolveResource` 的返回为准。资源读写仍按上面的 HATG 流程。内部维护扫描属于维护工作，普通任务无需运行；授权、正式登记和当前状态以各自的正式来源为准。
