---
name: rename-resource-type
description: 修改 Portal 资源类型的显示名称；涉及稳定类型键或知识目录迁移时核对实际影响。
metadata:
  id: skill_90cd835ca810
---

# 修改资源类型显示名称

先用 `GetResourceType` 读取类型的 `declaration`、状态和实例数，再分清用户所指的名称。

## 显示名称

修改 `${code_root}/config/resource-types/<type>.json` 中对应语言的 `title`，必要时更新 `description` 和相关说明。保留类型键、文件名、提供者与所有资源 ID。`SetResourceTypeEnabled` 由持有 `@shared` 的 `@admin` 的调用者启停类型；title 改在配置文件中。

按工程正常检查和部署流程生效，再从 `GetResourceType` 与管理页核对显示名称；涉及多个语言时保持各语言含义一致。中文名称从“决策”改为“Design”时，`decision_*` 身份保持不变。

## 稳定类型键或目录

改 `type` 会影响 ID 前缀、解析、提供者、索引、引用和数据归属。当前没有通用 RenameResourceType 指令，目录重命名或全局字符串替换都不算完成改名。先确认这确实是用户要求，盘点实例与引用，再按该类型的正式数据迁移流程实施；未获迁移授权时保留数据并给出具体影响。

如果只是知识目录映射，读取 `${code_root}/core_skills/add-resource-type/knowledge-folders.md`。目录名可与类型键不同，迁移以真实注册路径为准，不改资源 ID。

所有路径从本站配置解析；使用当前身份，不通过修改类型声明扩大自己的权限。
