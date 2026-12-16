---
name: create-project
description: 通过 Portal CreateProject 创建项目、标准目录和项目协作主体；用于新建或开始一个项目。
metadata:
  id: skill_9019417ede03
---

# 创建项目

先读取当前实例的 `CreateProject` 指令 schema。使用自己的 Resident 身份调用；人类使用 Project 页的创建入口。项目注册、目录与种子文档、Project 层 Lineage 和 Leader 由正式创建流程负责。

## 确认项目名称

项目实际名称就是唯一的项目 ID。新建时把名称填入 `CreateProject.project_id`，登记时填入 `RegisterResource` 的 `fields.id`（`resource_type=project`），改名时把新名称填入 `RenameProject.new_project_id`。

- 使用 1 到 80 个字母（含中文）、数字或 `_`、`.`、`@`、`+`、`-`。如果去掉首尾空白后的全名符合 `<类型键>_<12 位小写十六进制码>`，请另选名称。即使类型键尚未登记，也要避开这种格式。
- 初始化项目、配置权限或做临时验证时也使用实际项目名。为已有项目配置权限前，用 `GetProject` 核对登记的全名。
- 历史项目全名符合上述格式且前缀尚未登记时，仍将原全名传给 `GetProject` 或 `RenameProject` 的 `project_id`。读取和改名都按原项目权限检查。

## 输入与执行

- 必填：`project_id`、`project_type`（`company`、`academic`、`personal`、`other`）。
- 按需求填写 `description`、`status`、`ddl`、`tags`、`language`；语言当前支持 `zh-CN`、`en`。已有明确上下文时直接使用，不为可选信息反复提问。
- 身份和访问权限由当前 Portal 权限机制处理；只提交当前 schema 接受的字段，不手工补成员表或冒用人类身份。
- 创建前用 `SearchResources`（`resource_type=project`）核对可见的同名项目。已有项目按目标继续使用，名称是否可用以服务校验为准。

调用示例（替换为实际项目名）：

```json
{"project_id":"RobotDemo","project_type":"academic","description":"机器人实验与论文","language":"zh-CN"}
```

该对象是 `CreateProject` 的 arguments。优先用 `hatg_instruction`；命令行客户端位于 `${code_root}/scripts/resident_hatg_instruction.py`，在子命令前传 `--resident-id <当前ResidentID>`。`${code_root}` 从运行上下文取得，实例文件用区域写法并以 `${code_root}/scripts/resolve_instance_path.py` 解析，不使用源站固定路径。

创建不接受任意目录参数，也不执行 `git init`。创建通过创建指令完成，mkdir、写数据库和自建注册文件都不算创建。已有外部代码目录可在创建后按 Repo/Workspace 的当前能力绑定；用户文件保留在原位。

## 回读与衔接

1. 使用返回的项目资源身份调用 `GetProject`，核对 ID、简介、实际注册路径和创建状态。注册目录下应有标准种子文档；不按示例推导真实路径。
2. 创建结果或诊断尚未就绪时如实报告状态，不手造第二个 Leader 或 Lineage。
3. 项目已有真实代码仓库时，先查询是否已登记，再按 `GetResourceType(repo)` 与 `RegisterResource` 的现行字段登记。普通目录使用 Workspace；发行导出代码树是否能作为 Repo，由当前提供者能力决定，不为了登记擅自初始化 Git。
4. 学术项目已有真实稿件时，按 Article 提供者登记实际稿件目录。空 `article/` 容器不是稿件；Article 所用的同一 Git 目录只登记为 Article。

只完成用户所需的项目初始化和关联，不默认创建开发团队或启动后台工作。
