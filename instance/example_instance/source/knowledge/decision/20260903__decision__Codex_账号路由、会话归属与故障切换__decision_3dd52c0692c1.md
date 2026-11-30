---
kb_id: decision_3dd52c0692c1
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 29
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-30T04:31:30Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 9
metaness: 2
ai_generated: true
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/registrations.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/hosting.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_execution_accounts.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/runtime_domain.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex_capabilities.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/adapters.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/accounts.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex/backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex/turn_run.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/scheduler/service.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/views/agent_status_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/home.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/templates/index.html
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_codex_backend_options.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_codex_account_status_sections.py
  related:
  - decision_7956d7cb4bde
  - decision_d40f59f5508f
  - decision_4527448ad07f
  - decision_f1331d57be89
  - decision_91eb3626d323
  - decision_8ac0b5a6c0e5
  - decision_e587fe1c472e
  - decision_e30897dd3dc3
  - decision_4dea0db1f45a
  - decision_c47a13e8b962
  - decision_3e8c2a7f91d4
  supersedes: []
  derived_from: []
status: obsolete
---
# Codex 账号路由与故障切换的迁移入口

正文已归并到 AI员工 的 provider-account-usage Repo。请在 [Codex 账号路由与故障切换的迁移入口](repo_0cc377bb1dee/file/docs/routing/codex-account-routing.md) 阅读和维护，全部资料见 [Provider 文档目录](repo_0cc377bb1dee/file/docs/providers/README.md)。

## 历史测试证据

- `/opt/tfi/the-fourth-institute-dev/code/tests/cases/test_resident_provider_account_inheritance.py`（由 `d070df1bf01ab27f272c2945d692af07f21cc972` 退役）
