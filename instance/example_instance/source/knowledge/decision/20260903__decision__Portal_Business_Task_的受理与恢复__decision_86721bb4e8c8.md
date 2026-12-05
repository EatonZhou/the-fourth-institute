---
kb_id: decision_86721bb4e8c8
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 17
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T19:21:40Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 9
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/wall/backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/tasks/business_tasks.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/tasks/runtime.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/wall/search_catalog.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/summaries.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/reviews.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/reading_jobs.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/figure_jobs.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/assets.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/paper/collection_jobs.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/wall/test_background_process_execution.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/paper/test_paper_review_execution.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/paper/test_paper_ccf_enrichment_execution.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/tasks/store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_common/state/deletions.py
  related:
  - decision_25eb93d803a4
  - decision_6ad0384e020d
  - decision_e37f240e186d
  - decision_eb066fbea4ed
  supersedes: []
  derived_from: []
---

# Portal Business Task 的受理与恢复

Portal 里凡是要在后台持续推进的工作都是 Business Task：论文的摘要、精读和评审，WALL 任务，工作台生成，语义检索，工作摘要，脚本运行，执行结束事实的分发，资源的创建和登记，目录清理，向外部渠道发送消息等。任务在数据层只有一种：全站的任务都在同一张表 `business_tasks.tasks` 里，不按种类或按服务分表。服务、页面和审计对任务的不同展示，都是对这张表的投影。

用户提交一件事之后可以立即离开页面；进程重启、服务换代都不会让这件事丢失或停在半路，下次打开时看到的是它当前的进度或终态。

## 任务行和业务记录

一件事分成两部分保存：

- **任务行**记录这件事的生命周期：它是什么、由谁负责、做到哪一步、有没有出错、什么时候必须结束。所有种类的任务行形状相同，不为任何一种任务加专用列。
- **业务记录**留在功能自己的领域里，记录这件事的输入和结果，例如精读的分析文件、采集到的论文、工作台生成的计划、脚本的输出。结果本来就记在别处的种类（评审结果在 `paper.reviews`）没有单独的业务记录。

任务行的各项：

| 项 | 含义 |
| --- | --- |
| 种类、任务 ID | 一种任务的一次工作。同一 ID 重试时沿用已有的行；用户显式开始新一代工作时才分配新的 ID |
| 负责者 | 认领、执行和收尾这件事的服务（SocietyService、ResourceService、ExecutionService 或 Web），由种类的声明决定 |
| 对象 | 任务处理的资源 ID，例如论文、Resident、工作台、帖子、Lineage |
| 发起者 | 提交这件事的用户或 Resident |
| 顺序键 | 可选。顺序键相同的任务按受理先后一个接一个执行，例如同一个聊天的外发消息 |
| 合并键 | 可选。同一种类、合并键相同、还在排队的任务只保留最新的一条 |
| 状态 | 排队、运行、成功、失败、取消；到期处理进行中有一个内部状态 |
| 进度 | 一个对象：当前步骤的说明、完成数与总数等，页面直接展示，各种类填各自需要的项 |
| 取消请求 | 用户请求取消的时间 |
| 载荷 | 定位业务所需的可信事实和这一代工作的输入 |
| 结果引用 | 业务结果所在的记录 |
| 期限、下次尝试时间 | 期限是这件事必须结束的时间 |
| 持有者、租约到期时间 | 正在执行它的进程或 Resident，以及租约何时过期 |
| 尝试次数、最近的错误 | 每次没能推进都写明原因 |
| 创建、更新、结束时间 | 页面和审计直接使用 |

载荷只放可信的事实。凭证和请求会话留在各自的权限范围内，负责者执行时按领域记录重新核对代次、对象、接收人和所需的授权。

任务表是全站共用的基础设施，和公共连接层、指令回执同一类。各领域在自己的业务事务里经公共代码写任务行，只写自己负责的种类；任务行只记“还欠着一件事”和它的进展，业务事实仍在领域自己的记录里（decision_86aed2f0e8c7）。

## 种类声明

各领域在自己的状态声明中登记任务种类、负责服务、默认期限和排序、合并策略。公共任务层从本实例安装的声明收集策略，拒绝重复种类和未知负责服务。扫描者在负责服务内调用对应的运行或到期处理函数。

## 受理

负责者调用 `enqueue(connection, *, kind, task_id, payload, deadline_at, subject, actor)`，把自己的业务事务连接交给公共代码。事务回滚时，业务修改和任务行一起撤回；事务提交后，任务行就在那里，与进程是否继续运行无关。

一次删除在同一事务中冻结所有目标身份、代次和跨域清理步骤，登记一个由执行删除的服务负责的统一任务。清理按原目标幂等重试；对话事件、触发路径、Agent 轨迹和任务历史永久保留。

## 认领、执行与终态

- **每个负责者选出自己的扫描者。** SocietyService、ResourceService、ExecutionService 和 Web 各自按租约选出一个扫描者，租约记在 `business_tasks.scanner` 里负责者自己的那一行；扫描者只在各服务的主进程里运行，SocietyService 的只读子进程不参与。选举和续租由独立计时器推进。变化通知唤醒取件，延迟重试及到期按各自期限唤醒。扫描者只认领负责者是自己的任务行，按索引成批取到期的工作，认领时跳过别的扫描者已锁住的行。一个服务停下或重启，只影响它自己负责的任务。
- **执行位按负责者分开。** 一个服务的慢任务不占用别的服务的执行位。同一负责者内，各种类轮流取得执行位，一种任务积压时不会让其他种类一直等。
- **执行。** 业务处理在认领事务提交之后运行，执行期间续租，完成时按任务、持有者和尝试次数确认结果。运行函数可以完成任务，也可以返回一个延迟，表示稍后再观察；临时失败记下原因并退避。进程退出后，同一负责者的其他进程在租约过期后接手。同一外部动作可能在交付与确认之间中断，负责者按原业务 ID 核对已有结果。
- **到期。** 超过期限后，负责者的扫描者调用到期函数，由负责者在自己的领域里记下失败原因，或者核对已经存在的终态。到期函数只写负责者自己的领域，对别的领域只经对方的接口，到期处理也能重试。
- **没有处理方的任务。** 种类在本实例没有安装运行函数时，扫描者在期限到时把它判为失败，原因写“没有处理方”，任何任务都不会无声地停在半路。
- **取消。** 用户请求取消时记下取消时间，负责者在下一次推进时结束这件事并记为取消。
- **由 Resident 认领的任务。** 有些任务由 Resident 经指令认领，例如工作摘要；认领的 Resident 就是持有者，同样按租约续期，过期后可以被重新认领。

模型执行由 ExecutionService 按账号容量和会话独占调度，不是 Business Task；任务需要调用模型或 Resident 时，具体执行、会话和用量仍由 ExecutionService 负责。

## 进度、读取和变化通知

- 负责者在步骤或计数变化时更新进度；短时间内的多次变化合并为一次写入。
- 页面和指令读任务的状态、进度和时间时读任务行，读业务结果时读功能自己的记录，两者按任务 ID 或对象关联。“某个对象有哪些任务”“某个人或某个 Resident 名下还有哪些没做完的事”“全站有哪些任务过了期限”都是对任务表的一次查询。
- 公共任务状态声明生成数据库触发器。事务提交之后，变化通知唤醒相应负责者的扫描者，页面按任务身份重读（decision_abaedeefca6f）。

## 保留

任务行结束后永久保留，作为这件事的历史，不按时间清理；任务处理的对象删除后，它的任务行也照样保留。因此任务 ID 在一种任务里永远不重复使用，同一个对象反复要做的事，任务 ID 带上修订号或代次。只在排队和运行中的行上建立认领用的索引，历史再多，认领和到期扫描读的也只是未结束的那一小部分；按对象、发起者和种类查历史另有各自的索引。

## 短期线程

`start(task_id, target, ...)` 承载可以重新生成的短期工作，或者唤醒已经有持久任务兜底的工作。它只在本进程内防止同一 ID 的线程同时启动；线程继承已认证的操作身份和已有的生命周期范围，启动失败会释放占位，线程退出后清除登记。`is_active` 只回答本进程当前是否持有这个线程，业务完成与否从任务行和业务记录读取。
