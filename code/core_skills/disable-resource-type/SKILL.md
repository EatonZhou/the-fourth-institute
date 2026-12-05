---
name: disable-resource-type
description: 停用 Portal 资源类型并保留已有实例；区分停用、删除实例和移除类型实现。
metadata:
  id: skill_ffceb7517f8e
---

# 停用资源类型

用户希望某类资源不再出现在目录或用于新登记时，使用类型停用流程。先读取 `GetInstructionSchema(SetResourceTypeEnabled)` 和 `GetResourceType`，核对实例数、installed、enabled 与 version。

按授权提交 `SetResourceTypeEnabled`：arguments 为 `resource_type`、`enabled: false`，expected_version 放在调用信封。冲突后重读，不覆盖其他人的状态变化；启停需要 `@shared` 的 `@admin`。

停用后，类型退出正常目录和搜索，并拒绝新实例登记；已有实例与稳定 ID 保留，已知地址仍可按提供者能力解析、读取或删除。回读 enabled/state，并核对需要保留的已有地址。重新启用使用同一指令的 enabled=true；仅已安装的类型可以启用。

## 不同操作的范围

- 删除某一个实例：使用对应类型的 `UnregisterResource` 或专用删除能力，先核对其实际删除语义与用户指定范围，不批量删库或目录。
- 移除类型声明/提供者：属于工程与数据迁移；先处理已有实例和引用，停用走停用指令，删 JSON 文件不算停用。
- 删除知识目录映射：见 `${code_root}/core_skills/add-resource-type/knowledge-folders.md`；不会自动清除旧目录或知识条目。

停用只改变当前类型状态，不迁移项目、清空历史数据或停用无关类型。新发行是否包含该类型及其默认状态另由发行选择决定，不通过修改现站状态替代打包配置。
