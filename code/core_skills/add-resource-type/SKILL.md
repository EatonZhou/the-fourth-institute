---
name: add-resource-type
description: 新增 Portal 资源类型，或启用已安装类型；区分类型声明、提供者和知识目录配置。
metadata:
  id: skill_0ae956d22279
---

# 新增资源类型

资源类型是 `repo`、`decision` 等稳定类型键，定义资源身份、提供者及可用能力。先用 `ListResourceTypes`、`GetResourceType` 核实当前声明和状态；显示名称、类型键与知识目录映射分别维护。

## 已有类型

- 类型已经安装但停用：取得 `@shared` 的 `@admin` 后，按当前 `SetResourceTypeEnabled` schema 提交 `resource_type` 与 `enabled: true`，可在调用信封的 `expected_version` 中携带刚读到的版本；冲突后重读再判断。
- 类型未安装：按本站部署流程安装其功能，安装状态以实际安装为准，启用请求不改变它。
- 用户只是新增一个该类型的对象：读取 `GetResourceType` 能力，调用 `RegisterResource` 或类型专用创建指令，不新增类型。

## 真正的新类型

当前 ISA 没有创建类型声明的指令，`SetResourceTypeEnabled` 只负责启停。新增类型属于 Portal 工程开发：

1. 从实例配置取得 `${code_root}`，读取工程现行开发规则和相邻类型声明。
2. 在 `config/resource-types/<type>.json` 定义 `type`、`category`、中英文 `title`、`description`、`provider`、`catalog_section`、`catalog_order`、`registerable`、`scope`、`unit`、`enabled_by_default`。字段以当前类型注册器校验为准。
3. 实现或绑定正式提供者。声明可登记时，提供者实际实现 register；解析、读取、修改、删除和专用动作按该类型需要实现，不用第二份类型清单或直接写库补能力。
4. Markdown 知识类型还需核对知识目录配置与知识提供者的实际支持，见 `./knowledge-folders.md`。只加目录或 Typst 宏不足以建立资源类型。
5. 运行相应声明/提供者定向检查，按目标工程的正常流程部署。回读 `GetResourceType` 的 declaration、installed、enabled 和有效能力；声明原文不等于运行能力。

类型新增不意味着给用户新增实例、批量创建目录或迁移旧数据。没有工程修改权限时说明这一实际缺口。
