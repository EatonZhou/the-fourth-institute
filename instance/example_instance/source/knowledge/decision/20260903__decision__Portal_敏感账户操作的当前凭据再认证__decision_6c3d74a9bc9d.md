---
kb_id: decision_6c3d74a9bc9d
type: decision
project: AI员工
created_at: '2026-09-03'
version:
  number: 12
  created_at: "2026-09-03"
  created_by:
    user: ""
    agent: ""
  updated_at: "2026-12-05T19:21:46Z"
  updated_by:
    user: ""
    agent: "resident_6199a7a36480"
importance: 5
metaness: 2
ai_generated: false
links:
  source:
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/web/serve_management_portal.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/permission_system/access/portal_access_control.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/identity/portal_two_factor.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/identity/portal_passkeys.py
  - /opt/tfi/the-fourth-institute-dev/code/management_portal/static/settings.mjs
  - /opt/tfi/the-fourth-institute-dev/code/tests/features/telepus/test_portal_access_control.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/web/test_portal_two_factor.py
  - /opt/tfi/the-fourth-institute-dev/code/tests/core/web/test_portal_passkeys.py
  related:
  - decision_3fe3cca8fd95
  - decision_3bce8b455a3c
  - decision_ad7bdfde49ef
  - decision_626fb02b3894
  supersedes: []
  derived_from: []
---
# Portal 敏感账户操作的当前凭据再认证

用户已经登录后，浏览器会持续携带有效会话。修改密码、启用或停用两步验证、重新生成恢复码以及新增 Passkey 会改变以后用于登录的安全状态，因此 Portal 在执行这些操作前再次要求用户证明自己仍控制当前账号。本 Design 说明这种“当前凭据再认证”的用户体验、适用范围和组件协作。

## 先认识再认证

**当前凭据再认证**是在已有浏览器会话之外，再验证当前账号的密码和必要的第二因子。它只授权正在处理的敏感账户请求，不会创建另一种用户身份。

**敏感账户操作**是会改变登录凭据或认证配置的动作。当前包括修改自己的密码、开始设置 TOTP、重新生成恢复码、停用 TOTP 和开始注册 Passkey。

**第二因子**是密码之外的另一份身份依据。账号启用 TOTP 后，再认证还需要当前动态口令或一枚未使用的恢复码。

每个敏感请求都重新携带所需凭据，不保存可跨请求复用的证明。

## 用户会看到什么

安全设置中的敏感表单始终要求当前密码。账号启用 TOTP 时，表单还显示动态口令或恢复码输入框。提交期间相关控件禁用；成功后清空凭据输入，失败后保留当前页面并显示不会泄露凭据状态的错误。

## 设计点

### 再认证的含义

- **再认证只能确认当前浏览器会话对应的用户。** Portal 先验证会话，再使用该用户名检查当前密码；请求不能指定另一个账号，也不能只凭密码跳过登录会话。
- **再认证不会扩大业务权限。** 调用者身份与权限保持不变，验证成功只允许当前请求继续执行目标账户操作。
- **再认证结果当前不跨请求保存。** 连续执行两项敏感操作时，用户需要分别提供凭据；页面、操作类型和浏览器之间不共享成功状态。

### 当前密码和第二因子

- **每项敏感操作都验证当前密码。** 空密码或与服务端摘要不匹配时，目标操作不会开始。
- **启用 TOTP 的账号还要提供第二因子。** 用户可以输入当前六位动态口令或一枚未使用恢复码；状态不可读、输入缺失或验证失败时，拒绝继续执行目标操作。
- **第二因子保留自己的防重放和消费规则。** 动态口令不能重复使用已接受的时间计数，恢复码一旦验证成功便立即失效。
- **Passkey 当前不能替代安全设置中的再认证。** Passkey 可以用于登录，敏感账户表单仍使用当前密码和账号所需 TOTP。

### 各操作的认证强度

- **修改自己的密码需要当前密码和账号所需第二因子。** Portal 先检查两次新密码是否一致、是否符合策略以及是否不同于当前密码，再统一验证当前密码和账号所需第二因子并写入。新密码输入有误时不会提前消费恢复码。
- **首次开始设置 TOTP 只验证当前密码。** 此时账号还没有可用 TOTP；开始操作只生成待确认设置，用户必须随后输入新认证器产生的动态口令才能真正启用。
- **重新生成恢复码和停用 TOTP 都验证现有第二因子。** 使用恢复码完成证明时，该码会被消费；重新生成成功后旧恢复码集合整体失效。
- **开始注册 Passkey 时先完成再认证。** 注册验证阶段使用本次短期注册流程的 Token 继续，不重复询问密码；流程过期后必须重新再认证。

### 当前不使用再认证的操作

- **Passkey 登录使用设备上的认证器证明身份。** 登录成功后签发统一浏览器会话，这次登录不会成为后续安全设置的可复用再认证结果。
- **删除自己的 Passkey 当前只要求有效浏览器会话。** 查看安全状态和普通登出也不要求当前密码或 TOTP。
- **重置他人密码使用 ResetUserPassword。** 指令的授权要求见 decision_6eac174d85bf（默认方案对“共享”要求 `@admin`）；不要求目标用户提供当前凭据。这条路径拒绝重置调用者自己的密码，本人仍走当前凭据再认证流程。

### 失败、秘密与审计

- **再认证入口先检查登录和同源请求。** 未登录、来自其他网站或只携带 Agent token 的请求都不能进入当前密码验证。
- **凭据错误和业务错误保持分开。** 当前密码或第二因子错误产生权限失败，新密码策略错误产生输入失败；再认证完成后的业务失败不会跨组件恢复已经消费的恢复码。
- **当前密码和验证码只在认证边界内使用。** 明文、摘要和恢复码不会写入业务资源、访问审计、普通日志或错误响应。
- **密码、TOTP 或 Passkey 组件分别记录自己已提交的成功操作。**

## 操作与要求对照

| 操作 | 有效浏览器会话 | 当前密码 | 已启用时的 TOTP 或恢复码 |
| --- | --- | --- | --- |
| 修改自己的密码 | 必须 | 必须 | 必须 |
| 开始设置 TOTP | 必须 | 必须 | 尚未启用，因此不需要 |
| 重新生成恢复码 | 必须 | 必须 | 必须 |
| 停用 TOTP | 必须 | 必须 | 必须 |
| 开始注册 Passkey | 必须 | 必须 | 必须 |
| 删除自己的 Passkey | 必须 | 当前不需要 | 当前不需要 |
| 重置他人密码 | 按 ResetUserPassword 验证调用身份与指令权限 | 不使用目标用户密码 | 不使用目标用户因子 |

## 服务端怎样完成再认证

```text
验证浏览器会话并取得用户名
              ↓
验证当前密码
              ↓
账号启用 TOTP？──否──→ 进入目标操作
       │
       是
       ↓
验证动态口令或消费恢复码
       ↓
进入密码、TOTP 或 Passkey 组件
       ↓
目标组件提交状态并记录审计
```

PortalCredentialStore 是保存密码摘要的组件。PortalTwoFactorStore 是保存 TOTP 状态和恢复码摘要的组件。目标 Handler 是接收某个账户请求的服务端入口，它按上图顺序调用两者，再交给负责修改相应状态的密码、TOTP 或 Passkey 组件执行目标操作。

前端字段 `current_password` 承载当前密码。再认证统一使用 `verification_code` 承载动态口令或恢复码；首次 TOTP 设置确认使用 `code` 验证新认证器。浏览器为密码输入使用 `autocomplete=current-password`，帮助密码管理器识别其用途。字段名属于接口协议，用户界面只显示普通语言标签。

服务端通过 `PortalTwoFactorStore.verify()` 验证动态口令或消费恢复码。启用或停用 TOTP、修改密码等需要撤销其他浏览器会话的操作会增加账号 `session_version`，再为当前浏览器签发新版本会话。密码和第二因子尝试限制与登录共用，见 decision_3bce8b455a3c。再认证组件只返回验证结果，最终状态变化和会话撤销仍由目标操作负责。
