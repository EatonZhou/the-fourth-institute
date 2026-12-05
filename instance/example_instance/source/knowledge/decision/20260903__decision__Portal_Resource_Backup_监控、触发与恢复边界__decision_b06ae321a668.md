---
kb_id: decision_b06ae321a668
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 41
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T05:12:48Z"
  updated_by:
    user: ""
    agent: "resident_e8b66d1ae69d"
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
  - /share/Services/resource-backup/README.md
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

本站用户级定时器每天 03:30 用 pg_dump 对 PostgreSQL 整库做目录格式转储。转储通过目录校验后正式保存在另一块物理盘的 `/data2/dirtybase-backup/pg-dumps/`，本机保留最新七份。随后用 Restic 加密复制到 Google Drive 的 `Dirtybase Portal/Backups/database-dumps` 独立仓库，云端保留最近七天的每日副本和最近四周的每周副本。上传失败时本地转储仍可用于恢复。实例根目录的 `database-dump-status.json` 指向本实例转储任务的 `status.json`。备份页只读此入口，分别使用转储和上传的成功时间衡量新鲜度；状态文件缺失时，两项均显示缺少成功记录。

WAL 归档尚未启用，数据库恢复点取最近一份可用转储。

## 当前文件保护

本站另有用户级文件备份定时器，每天 04:30 运行，等待同日正在执行的数据库转储结束。Restic 先将选定文件加密增量备份到另一块盘的 `/data2/dirtybase-backup/files`，再复制到 Google Drive 的 `Dirtybase Portal/Backups/files`。两个仓库使用相同分块参数，各自保留最近 7 个每日、4 个每周及 12 个每月快照。云端失败时记录失败，并保留本地成功信息。Portal 通过实例的 `file-backup-status.json` 只读展示各副本的新鲜度。

范围包含各项目知识库及附件、项目直属文件、Lineage 与 Resident 的直属身份文件、Provider 记忆目录、共享盘顶层除 Projects 与 Agents 之外的内容、实例上传文件、功能数据、Provider 状态、secrets 和实例配置，以及 SSH、systemd 用户单元、rclone、gh 与备份脚本。排除 Workspace、shared、项目工作数据、论文库、Provider 账号会话存档、密码文件、依赖与可重建缓存，以及实例 runtime、cache 和 migration-backups。文件和库的恢复点可能相差备份期间的修改。

整机恢复说明见本 Design 的附件《整机恢复.md》和 Drive 备份根目录中的同名文件。先凭机外 Restic 密码与 Google 登录重建远端，再恢复。

## 历史资料与恢复

历史 Restic 仓库、云端数据、密码引用、配置与运行记录应保留。Restic 二进制与独立恢复资料继续供维护者恢复使用。恢复需要明确选择历史快照、目标目录和影响范围，在 Portal 页面之外执行；保留资料不等于已经完成恢复验证。

## 生产入口

Portal System 不登记旧备份的手动、定时 Event、执行 Effect 或连线。旧流程的关键状态、完整内容、校验、深度校验、retention、prune、云复制与探针均不执行。已安装实例还需移除旧 systemd 服务与定时器、独立后台维护任务及旧 CLI 入口，避免绕过已下线流程继续写入仓库。

备份页面通过 GetResourceBackupOverview 读取每日数据库转储与文件备份的本地和云端成功时间，并展示实例配置的恢复指南。实例维护者管理定时任务和恢复操作。
