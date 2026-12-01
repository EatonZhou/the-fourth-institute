# 使用示例

- “创建一个 RobotDemo 学术项目，用来记录机器人实验。”：核对不存在后调用 CreateProject，回读项目状态。
- “新建一个中文名字的个人项目，种子文档用英文。”：使用该名称和 language=en；允许中文名称，不按旧英文正则拒绝。
- “把现有代码目录接入新项目。”：先创建项目，再按现行 Repo/Workspace 能力关联现有目录；CreateProject 没有自定义 path 参数，不搬目录或执行 git init。
