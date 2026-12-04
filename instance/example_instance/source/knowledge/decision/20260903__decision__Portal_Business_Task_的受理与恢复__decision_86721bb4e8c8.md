---
kb_id: decision_86721bb4e8c8
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 10
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-04T11:22:20Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 9
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/wall/backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resources/business_tasks.py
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
  related:
  - decision_25eb93d803a4
  - decision_6ad0384e020d
  - decision_e37f240e186d
  - decision_eb066fbea4ed
  supersedes: []
  derived_from: []
---
# Portal Business Task 的受理与恢复

Paper 登记成功后，即使 Web 随即重启，摘要和资产提取也应能接着处理。功能在受理业务的数据库事务中登记要做的工作。用户可以立即离开页面；下次打开时，看到的是功能已保存的进度或终态。

## 业务记录和任务行

业务负责者决定谁可以提交、要处理哪个对象、什么结果算完成，以及到了什么时候此次工作应当结束。负责者调用 `enqueue(connection, *, kind, task_id, payload, deadline_at)`，把自己的事务连接交给公共层。事务回滚时业务修改和任务行一起撤回。同一类任务的同一 ID 在重试时沿用已有记录；用户显式开始新一代工作时才分配新的任务身份。

任务行保存类型、业务 ID、到期时间、下次尝试时间、状态、租约、尝试次数和最近错误。载荷只保留定位业务所需的可信事实。服务恢复时按领域记录核对代次、资源、接收人及所需授权。凭证和请求会话留在各自的权限边界内。

## 冷启动、认领与终态

每次 Web 启动，各已安装领域通过 `business_tasks.handlers` 注册运行和到期处理函数。竞争同一个数据库的扫描者使用租约选出一个认领者，按索引分批取到期的工作。业务处理在认领事务提交之后运行。执行期间续租，完成时按任务、持有者和尝试次数确认结果。进程退出后，其他进程可在租约失效后接手。同一外部动作在交付与确认之间可能中断，领域处理器须按原业务 ID 核对已有结果。

运行函数可以完成任务，也可以返回正的延迟秒数，由扫描者稍后再次观察。临时失败记录错误并退避。超过业务期限后，扫描者调用到期处理函数，由领域按当前代际持久记录失败原因或核对已有终态。到期处理也能重试。页面读取业务记录；持续处理和超时收尾都由后台驱动。

Paper、WALL、公告分类、Home 报告和工作台用这套机制推进功能任务。Society 用它分发已提交的结束事实，每个观察者独立确认。投影释放、投递核对和取消清理也各自保留待办。领域持有详细记录时，任务只携带记录的标识。任务调用模型或 Resident 时，具体执行、会话和用量仍由 ExecutionService 持有。

## 短期线程

`start(task_id, target, ...)` 可以承载可重新生成的短期工作，或唤醒已有独立恢复机制的工作。它只在本进程内防止同 ID 的线程同时启动。线程继承已认证的操作身份和已有生命周期范围，启动失败会释放占位，线程退出后清除登记。`is_active` 只回答本进程当前是否持有这个线程；业务完成与否从领域记录读取。
