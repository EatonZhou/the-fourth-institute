---
kb_id: decision_b06ae321a668
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 33
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-27T15:04:01Z"
  updated_by:
    user: ""
    agent: "resident_a449a0506c41"
importance: 8
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/http_resources.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resource_backup_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resource_backup_policy.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resource_backup_runs.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resource_backup_values.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/serve_management_portal.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/resource_backup.html
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/resource_backup.js
  - /opt/tfi/the-fourth-institute-dev/code/tests/cases/test_resource_backup_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/cases/test_resource_portal_routes.py
  - /share/Services/resource-backup/README.md
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/backup_lineage.py
  - /opt/tfi/the-fourth-institute-dev/code/scripts/resource_backup_lineage.py
  related:
  - decision_4637ca4a69e2
  - decision_3fe3cca8fd95
  - decision_68215b3a825b
  - decision_5ff0cb51ed84
  - decision_481dc4e6292c
  - decision_ed57c4ad1001
  - decision_4a9ba5dfada6
  - decision_b6e74d78f7b6
  supersedes: []
  derived_from: []
---
# Portal Resource Backup 监控与历史恢复边界

Portal 保留既有备份的只读状态、历史运行记录和恢复指南。当前没有本地 Restic 备份生产流程，也没有依赖本地快照的 Google Drive 复制或探针入口。新备份实现另行设计。

## 历史资料与恢复

历史 Restic 仓库、云端数据、密码引用、配置与运行记录应保留。Restic 二进制与独立恢复资料继续供维护者恢复使用。恢复需要明确选择历史快照、目标目录和影响范围，在 Portal 页面之外执行；保留资料不等于已经完成恢复验证。

## 生产入口

Portal System 不登记旧备份的手动、定时 Event、执行 Effect 或连线。旧流程的关键状态、完整内容、校验、深度校验、retention、prune、云复制与探针均不执行。已安装实例还需移除旧 systemd 服务与定时器、独立后台维护任务及旧 CLI 入口，避免绕过已下线流程继续写入仓库。

备份页面读取历史状态和恢复指南。执行流程缺失时，固定请求不得被受理，不显示有效的下次运行时间；不得把历史成功时间表述为仍在执行自动备份。普通用户无需提供云端文件夹 ID 或读者名单，新备份实现及其受限根由维护者统一配置。
