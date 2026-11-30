---
kb_id: decision_4dea0db1f45a
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 180
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-11-30T04:31:32Z"
  updated_by:
    user: ""
    agent: "resident_60ae6d0cdf74"
importance: 8
metaness: 1
ai_generated: false
status: obsolete
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/home.js
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/views/agent_status_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/http_agent_status.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/serve_management_portal.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_claude_account_usage.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/resources.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/monitor.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/claude_account_usage.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/exchange_rates.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/balance_adapters.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/isa.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/intake_domain.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/isa/execution.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_account_resources.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_account_exchange_rates.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/accounts.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/adapters.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/quota.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex/quota.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/accounts/usage_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/catalog.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/scheduler/service.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/service.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_account_close_threshold.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_codex_quota_reserve.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/society_service/resident/usage_projection.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/agent_data/data_store.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/turn_usage.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex/turn_run.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/native/socket_backend.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/execution/providers/codex_app_server_client.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/execution/test_execution_token_usage.py
  related:
  - decision_898b8911a2ff
  - decision_4527448ad07f
  - decision_2a3ff353165c
  - decision_481dc4e6292c
  - decision_ed57c4ad1001
  - decision_fc26f883773d
  - decision_00546e28e1e0
  - decision_c524c775e0be
  - decision_f560803947c6
  - decision_e30897dd3dc3
  - decision_ef80c6d3b5ee
  - decision_3e8c2a7f91d4
  - decision_6c2f91a7d84e
  - decision_6ad0384e020d
  - decision_7956d7cb4bde
  - decision_25eb93d803a4
  - decision_8ac0b5a6c0e5
  - decision_3dd52c0692c1
  - decision_c47a13e8b962
  - decision_b1ab45c4b3ec
  supersedes:
  - decision_fc26f883773d
  - decision_3dd52c0692c1
  - decision_7956d7cb4bde
  - decision_6c2f91a7d84e
  - decision_44f8f67d7390
  - decision_c47a13e8b962
  - decision_ccbb1cac24aa
  - plan_8e8c946b93aa
  - plan_47ca2579a590
  - decision_d40f59f5508f
  - decision_f1331d57be89
  derived_from:
  - decision_6ad0384e020d
  - decision_25eb93d803a4
---
# AI 账号：注册、路由、额度与 Token 统计

> 此 Decision 已迁移并停止维护。历史全文与附件保留在版本记录及新 Repo 的 `archive/` 中。

当前唯一知识入口：`information_3b5007418cb7`。

分层正文、数据、报告与可视化：`repo_0cc377bb1dee`。

- [Repo 总目录](repo_0cc377bb1dee/file/README.md)
- [可视化总览](repo_0cc377bb1dee/file/visualizations/total.md)
