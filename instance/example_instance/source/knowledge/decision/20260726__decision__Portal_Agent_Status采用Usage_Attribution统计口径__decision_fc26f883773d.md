---
kb_id: decision_fc26f883773d
type: decision
project: AI员工
created_at: '2026-07-26'
version:
  number: 34
  created_at: "2026-07-26"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-30T05:29:21Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 8
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/http_agent_status.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/monitor.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/usage/token_usage_snapshot_cache.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/usage_projection.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex_app_server_client.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/views/agent_status_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/templates/index.html
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/home.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/home_usage.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_home_components.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/portal_workbench.js
  related:
  - decision_4527448ad07f
  - decision_8ac0b5a6c0e5
  - decision_00546e28e1e0
  - decision_4dea0db1f45a
  - decision_3e8c2a7f91d4
  supersedes: []
  derived_from: []
status: obsolete
---

# Token 用量展示与归因的迁移入口

## 规范

正文已归并到 AI员工 的 provider-account-usage Repo。请在 [Token 用量展示与归因](repo_0cc377bb1dee/file/docs/usage/usage-attribution.md) 阅读和维护，本条目不再维护独立正文。

## 执行

原资源 ID、创建信息和历史版本保留。2026-11-16 按文件夹唯一入口要求迁移，迁移前版本为 31；正文独有信息及链接保留在目标附件。

首页用量的统计日期取自 Resident 用量投影的本地观察时间。一次请求中，所有 Provider、账号和缓存口径的图表沿用该日期；账号读取跨过午夜时，下一个请求才进入新一天。历史小时按所属日期的时区偏移分桶。
