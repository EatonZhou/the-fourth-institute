---
kb_id: decision_b06ae321a668
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 42
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T09:26:11Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/http_resources.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/backup/backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/serve_management_portal.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/backup/templates/resource_backup.html
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/backup/static/resource_backup.js
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/backup/test_resource_backup_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/web/test_resource_portal_routes.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/backup/http_resource_backup.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/backup/instructions.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/features/backup/web_isa.py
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

Portal 备份页分别显示每日数据库转储和文件备份的本地、云端最近成功时间。任一副本从未成功或超过两天没有成功，应单独标出。

## 当前数据库保护

实例维护者对完整数据库做经校验的转储，存放在独立磁盘并加密复制到异地。本地和远端独立轮换，上传失败仍保留可恢复的本地转储。实例根目录的 database-dump-status.json 指向转储任务的状态文件，备份页分别读取转储和上传的成功时间，缺失时分别显示。

仅配置转储的实例使用最近一份可用转储作为数据库恢复点。

## 当前文件保护

文件备份在数据库转储后按实例配置运行。选定文件先在独立磁盘形成加密增量快照，再复制到异地。两个仓库各自执行保留策略，分别记录最近成功和失败。Portal 通过实例的 file-backup-status.json 展示两处副本的新鲜度。

实例维护者列明知识、附件、配置、凭据与运行所需文件的备份范围，以及缓存、可重建数据和另行备份内容的排除项。文件与数据库的恢复点可能相差备份期间的修改。

实例维护者保存机外解密材料、访问凭据和整机恢复步骤，并用实例配置向备份页提供恢复指南。

## 历史资料与恢复

历史 Restic 仓库、云端数据、密码引用、配置与运行记录应保留。Restic 二进制与独立恢复资料继续供维护者恢复使用。恢复需要明确选择历史快照、目标目录和影响范围，在 Portal 页面之外执行；保留资料不等于已经完成恢复验证。

## 生产入口

Portal System 不登记旧备份的手动、定时 Event、执行 Effect 或连线。旧流程的关键状态、完整内容、校验、深度校验、retention、prune、云复制与探针均不执行。已安装实例还需移除旧 systemd 服务与定时器、独立后台维护任务及旧 CLI 入口，避免绕过已下线流程继续写入仓库。

备份页面通过 GetResourceBackupOverview 读取每日数据库转储与文件备份的本地和云端成功时间，并展示实例配置的恢复指南。实例维护者管理定时任务和恢复操作。