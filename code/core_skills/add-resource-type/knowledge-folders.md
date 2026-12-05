# 知识目录配置与资源类型

共享知识目录配置保存各目录的 `id`、`folder`、`description` 和可选的 `param`。新项目据此创建知识目录，知识读取器用它解析目录映射。

用 `SearchResources` 查询 `resource_type=knowledge_tags`，再用返回的资源 ID 调用 `ReadResource`。修改需要 `@shared` 的 `@admin`。保留无关条目，用 `UpdateResource` 对该资源提交 `changes.content`（序列化为字符串的完整 JSON 数组），在 `changes.expected_version` 填入刚读到的版本。版本冲突时重新读取并合并。

新增知识类型需同时满足类型声明、提供者能力和知识目录配置。只修改目录配置不会给新类型补齐提供者或类型声明。已有项目的目录不会因改列表而自动迁移，先盘点实际路径与引用，按用户明确的迁移范围处理。

只改显示名称不改变稳定类型键和资源 ID。删除目录映射也不等于删除资源或停用类型。Typst 宏仅在目标项目确实使用相应模板时按其工程规则维护，不是 Portal 资源类型管理的必经步骤。
