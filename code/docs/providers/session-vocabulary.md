**Portal AgentData 四个核心词汇**

- **Segment**：一条不可变内容事实。例如一段用户输入、一条模型消息、一次工具调用及其
  结果，或一次压缩结果。每条 Segment 有独立 ID、时间、Actor 和产生来源；Segment
  Store 不区分内部来源与外部来源，也不负责入口协议的重连和重复投递处理。
- **Sequence**：某个 owner 当前采用的有序 Segment 引用集合。它可以增、删、替换和
  重排，只表达当前选择，不记录编辑过程。
- **Execution**：一次 Portal AI 执行的长期摘要。它记录 Agent、发起 Actor、Provider、
  Provider Session、开始与结束时间、终态和 Token usage；正文仍由 Segment 保存。
- **Provider Session**：AI 后端提供的长期会话身份。它不关联 Sequence：会话一路收到过
  的内容（transcript）和继续工作时采用的上下文（context）都从 Agent 的完整轨迹中读出
  （decision_b1ab45c4b3ec；transcript ET 2026-10-06，context ET 2026-10-07）。

`agent_trace` 是 Sequence 目前唯一的用途；Provider 会话的 transcript 和 context 是对它的读取，
不是额外的数据实体或另一套存储。Chat 也不是新的内容实体；它只是对 Segment 的当前
展示顺序和状态投影。

例如，用户说“把登录按钮改成蓝色”，AI 回应、调用工具并给出最终结果：

```text
Provider Session: thread_123

Execution: execution_1
├── Segment 1：用户输入
├── Segment 2：AI 说明“我先检查代码”
├── Segment 3：工具调用、输入、结果
└── Segment 4：AI 最终回答

Agent 当前 Sequence（完整轨迹）
└── [Segment 1, Segment 2, Segment 3, Segment 4]
```

thread_123 收到过什么不另记一份：从 Agent 的完整轨迹中读出绑定到它的执行
（这里是 execution_1）写下的 Segment，就是它的 transcript；从其中最后一次压缩开始的部分
就是它当前的 context（这里没有压缩，两者相同）。

若 Harness 把 Segment 1 改写成 Segment 1'，系统创建新的不可变 Segment，并记录
Segment 1' 由 Segment 1 转换而来。某个 Agent 可以把自己的 Sequence 改为
`[Segment 1', Segment 2, Segment 3, Segment 4]`；其他 Agent 仍可继续引用 Segment 1。

Portal Chat 是 Segment 与当前展示状态的查询结果。前端一条消息通常引用一个 Segment；
消息里的多个自然段仍属于同一个 Segment。
