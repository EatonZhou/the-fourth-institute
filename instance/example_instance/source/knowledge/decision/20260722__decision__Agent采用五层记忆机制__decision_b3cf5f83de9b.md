---
kb_id: decision_b3cf5f83de9b
type: decision
project: AI员工
created_at: 2026-07-22
version:
  number: 1
  created_at: "2026-07-22"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-09-07T14:43:05Z"
  updated_by:
    user: ""
    agent: "resident_3f195a3fa04d"
importance: 9
metaness: 4
ai_generated: false
links:
  source: []
  related: []
  supersedes: []
  derived_from: []
---

# Agent 的五层信息视野

Agent 无法在每轮同时装入全部历史、知识和文件。五层信息视野按照信息与当前工作的距离组织发现方式：越靠近当前轮，运行时越需要稳定提供；越远离当前轮，越依赖绑定、检索和主动探索。层级描述可见性和读取责任，不表示可信度或物理存储位置。

![Academic schematic for decision_b3cf5f83de9b](decision_b3cf5f83de9b/academic_schematic.png)

## 五层模型

| 层级 | 名称 | 包含什么 | 怎么读取 |
| --- | --- | --- | --- |
| L0 | 当前轮 Prompt 和视野 | 当前用户 Prompt，以及系统在本轮直接提供给 Agent 的信息 | 本轮一定输入给模型 |
| L1 | Context | Agent 自己的对话历史、工具结果和压缩后的历史摘要 | 每轮都使用当前保留的 Context，但不保证包含未经压缩的全部历史 |
| L2 | View Binding | 明确绑定给当前 Agent 的其他 Agent Context、知识条目、Skill、产物或文件 | 每轮先查看 Binding 列表，再按当前任务读取相关内容 |
| L3 | Knowledge Base / Skill 库 | 没有显式绑定，但已经登记在项目知识库或 Skill 库中的信息 | 任务需要时自动检索；可能漏掉已经存在的相关内容 |
| L4 | 文件系统和网络 | 其他磁盘文件、外部服务和互联网信息 | L0–L3 不足，或任务明确要求时，通过工具查找 |

## 每轮读取流程

每轮工作按以下顺序获取信息：

1. 读取 L0。
2. 使用 L1 中当前保留的 Context。
3. 查看 L2 的 View Binding，并读取与本轮任务相关的来源。
4. 信息不足时搜索 L3。
5. 仍然不足时搜索 L4。

如果任务明确指定了某个文件或网址，可以直接读取 L4，不必机械地走完前面的层级。

## View Binding

View Binding 的作用是把某个信息来源明确提升到 L2，使 Agent 每轮都知道这个来源存在。

一条 Binding 至少记录：

- 来源的统一 ID；没有统一 ID 时才使用文件路径。
- 一句话说明这个来源为什么与当前 Agent 有关。这句话可以为空。
- 读取方式：必读、自动读取、按需读取或仅手动读取。
- 使用最新内容，还是固定到某个版本或时间点。

Binding 不复制来源内容。知识条目原本属于 L3，绑定后只是对当前 Agent 变成 L2；删除 Binding 后，它仍然是原来的 L3 知识。

仅把 Binding 写进文件还不够。运行时必须在每轮开始前读取 Binding，并把必读内容直接放入模型输入。对于按需来源，运行时至少要把来源名称、用途和读取方法告诉 Agent。

## 读取方式

- 必读：本轮必须放入模型输入。无法读取时，本轮应直接报错，不能假装已经读取。
- 自动读取：运行时根据当前 Prompt 判断是否相关，相关时读取。
- 按需读取：先告诉 Agent 这个来源存在，Agent 需要时再读取。
- 仅手动读取：只有用户明确要求时才读取。

读取方式和层级是两件事。例如，知识库中的安全规则虽然默认属于 L3，也可以设为必读；很久以前的 Context 虽然属于 L1，也不应该每轮完整输入。

## 设计边界

五层表示读取优先级，不表示文件实际存在哪里，也不代表信息是否可信。所有层级仍然受权限和 token 上限约束。

本设计只确定五层含义和读取顺序，不限定具体检索算法、文件格式或数据库实现。

## 协作示例

1. A和B都在对同一个工作区工作, B的结果会影响到A. 当B在运作完的时候, 会给A的mailbox发一条信息, 比如"文件夹结构已改变, 可以参考resident_xxx的工作内容". 那么在A在下一次被出发的时候, 它的 prompt 就会有如下结构:
  ```然后在A下一次被启动的时候, 它的prompt里会有
  <mailbox>
  <B> 文件夹结构已改变, 可以参考resident_xxx的工作内容
  </mailbox>
  <user_prompt>
  xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
</user_prompt>
  ```
在这个例子中, 用这个例子来讲, mailbox的内容就是L0, 但是"resident_xxx的工作内容"就是L2.
