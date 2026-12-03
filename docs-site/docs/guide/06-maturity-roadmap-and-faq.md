# 6. 团队能力演进阶梯与避坑 FAQ

很多团队看到 TFI Portal 功能这么多，很容易产生“必须一口气全部搭完才能开始用”的心理负担。  
完全没必要！我们自己也是从最简单的单机对话一步步长出来的。这里**不给你画焦虑的时间表**，只按**能力阶梯**列出清晰的三个阶段——每个团队按自己的节奏走到哪一步、就享受哪一步的红利。

---

## 一、团队能力演进三阶段

### 阶段一：运行需要的最小单位（先跑通，立刻产生价值）
先把最精简的闭环立起来，完全不碰复杂网络和选配外挂：
- [ ] 在一台 Linux 机器上跑起个人本地 Portal 实例并创建首位管理员；
- [ ] 在 **Portal 管理 → AI Backend** 注册第 1 个可用的 AI 账号（订阅或 API 均可），完成 **测试并设为默认 AI**；
- [ ] 在 Society 打开 **Ask Me Anything（AMA）** 完成首次对话，确认全链路跑通；
- [ ] 建出第 1 个真实业务 **Project**，开始把有价值的讨论随手“归档到知识库”，习惯用统一资源 ID 串联资料。

### 阶段二：逐渐扩展到可选的更多功能（从个人升级到团队日常运转）
当大家觉得好用、想让整个团队 24 小时协同起来时，按需逐项解锁：
- [ ] **团队共享部署**：迁到常驻 Linux 服务器（专用非 root 用户），选好局域网 / 虚拟内网 / 公网 VPS 隧道中的一种方式让全员随时连入，配通出站代理与 `NO_PROXY`；
- [ ] **人员与多账号池**：邀请团队成员，按需启用 PAR 权限系统；挂入多个 AI 账号、设好默认账号排序和**额度耗尽自动切换**，防止多人并发撞限流；
- [ ] **打破网页边界**：绑定 **Telepus（微信扫码 / Telegram）** 用上手机助手与微信提醒“引用即回复”；在 **Chatroom** 里习惯 `@resident` 拉专家进群；看起首页的 **Notice Board** 和 **Portal Pulse**；
- [ ] **后台自动巡逻**：配起团队的第一个 **Daily News** 栏目，或用定时模板养出论文搜集、知识库巡检、容量告警等后台 Resident；
- [ ] **按需加装外围设施**：有需要再分别找 `Portal 开发` 或 `Device Lineage` 装上 PPT 预览（LibreOffice）、视频汇报（FFmpeg）、LaTeX（TeX）、GPU 服务器监控、大盘挂载、SMTP 邮件和定时备份；邀请同事本机的外部 Agent 接入。

### 阶段三：进阶的自我迭代和开发（让 Portal 和团队一起演化）
当 Portal 成为团队的日常中枢后，释放它的终极形态：
- [ ] **边使用边改造 Portal**：把日常遇到的 Bug 和顺手的小需求直接丢给自带的 **`Portal 开发`** 团队，体验 WALL 卡片墙治理、TAU 自动验收和 Dev → Release 定向发布；
- [ ] **定制你的专属界面**：用 **`投影工坊`** 找 `前端投影设计师` 把高频团队包装成团队专用工作台并挂上顶栏，甚至用**反向整理**反推 Lineage 流程升级；
- [ ] **资产复利与组织自演化**：把团队验证好用的提示词和协作图沉淀成 **Skill**、**模板** 与 **Function Block**；用 **Family** 封装复杂部门、用 **并行实现探索** 攻克难题，真正跑出“人的管理重心逐步上移”的复利效应。

---

## 二、新团队高频踩坑 FAQ（人机双轨排障）

### Q1：我给 AMA 或 Resident 发了消息，但它一直没回复，怎么办？
**人类先看 3 个地方**：
1. 看看右上角 **Portal 管理 → AI Backend**：是不是只保存了账号，**忘了点“测试并完成”并勾选设为默认 AI**？（这是新部署第一高频原因！）
2. 看看首页的 **AI Activity & Accounts** 面板：当前绑定的执行账号是不是额度见底被 **Close 阈值**暂停了，或者订阅登录过期了？
3. 看看对话区下方：前面是不是还有别的消息正在排队，或者提示服务正在重启？

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的无回复排查指令清单</summary>

1. 调用 `GetPortalStatus` 检查 Web / SocietyService / ExecutionService / ExecutionWorker 与对应 Provider 服务是否健康。
2. 调用 `ListBackendRoles` 与 `ListProviderAccounts` 确认 `default` 角色已绑定有效账号，账号 `enabled=true` 且 `login_state=logged_in`（非 `login_expired` / `logged_out`）。
3. 调用 `ListResidentStates(resident_ids=[<目标ID>])` 查看 `work_state`、`queued_count`、`intake_state` 和 `execution_gate.reason`。
4. 如需排查具体某条输入卡在哪个阶段，调用 `GetInputState` 查看排队位置与阶段诊断。

</details>

### Q2：订阅制 AI 账号（Codex / Claude）怎么老掉登录？
**最常见原因**：把本机终端登录过的账号目录**复制了一份**给 Portal！复制会导致两边各拿一份 refresh token，只要一方自动刷新了登录，另一方的旧 token 立刻作废。  
**正确解法**：删掉多余副本，直接在 Portal 管理里把 `account_dir` 指回原有账号目录，让两边共享同一个目录和平共处；过期后在首页或管理页点“重新登录”即可刷新后台状态，不用重启正在跑的其他会话。

### Q3：公司内网有代理，或者连局域网自建大模型一直报错，怎么查？
- **常见现象 1（海外模型连不上）**：需要在 **Portal 管理 → 网络设置** 中填入可用代理；保存后新启动的服务会立刻生效，已在运行的服务需重启加载新代理。
- **常见现象 2（局域网模型反而连不上）**：多半是代理把内网请求也截走了！把局域网模型服务器的 IP/域名加入网络设置的 **`NO_PROXY`** 白名单即可。
- **常见现象 3（第三方 OpenAI 兼容接口报错）**：并非所有“OpenAI 兼容”接口都支持 `/responses` 或 Anthropic Messages，请打开该模型 API 的高级设置点一次 **检测接口协议**，并以真实测试结果为准。

### Q4：Resident 默认能在主机上跑命令，会不会把服务器上的重要文件误删了？
这是一个必须重视的安全边界，Portal 靠三道防线兜底：
1. **操作系统级隔离（最重要！）**：务必用**独立的普通非 root Linux 账号**运行 Portal，只让这个账号能访问 Portal 自己的数据目录和需要协作的目录，宿主机其他重要数据和管理员文件自然碰不到。
2. **单 Resident 权限预设**：对不需要改文件的只读调研型 Resident，可以在它的对话设置里把 **Permissions** 调为更严格的只读/受限预设。
3. **PAR 权限与临时凭证**：开启权限系统后，Resident 在 Portal 内部只能操作自己被授权的资源，绝不暗中借用提问用户的管理员权限；需要额外权限时必须走明确审批卡片，用完即收。

### Q5：某个 Resident 正在长对话里干活，想给它换个更强的模型或换个有额度的账号，会丢记忆吗？
**不会丢！** 在该 Resident 的对话设置里调整模型、推理强度或切换账号，Portal 会先等它手头这一步安稳收尾，保留已有排队消息，并尽量**保留上下文**完成会话切换（你也可以开启 **在当前帐号额度用完时是否自动切换**，以后撞额度全自动无感切）。

### Q6：多人一起用的时候，怎么防止实习生误改别人的核心项目？
打开 **Portal 管理 → 执行设置** 中的 **权限系统** 开关，并在“用户”分栏把实习生的 User 分类设为 **实习用户**：
- 实习用户默认能读共享资料、管理自己新建的项目，但**改不了别人的项目**；
- 需要他参与某个具体项目时，管理员在 **权限表项** 里加一条 `(该用户, @contributor, 该项目)` 即可精确放权；
- 如果不小心把权限方案改错导致管理员自己被挡住？别慌，Portal 管理员永远有保底权限直接切回默认方案或临时关闭开关。

### Q7：开源发行包里自带了什么，哪些需要我们自己从零搭？
- **已经自带（开箱即用）**：完整的核心服务与安装器、**`Portal 开发`** 自演化开发团队、**`投影工坊`**、**`Telepus`** 通信团队、**`WALL`**、**`Portal System`**（含 Pulse 能力）、**`Device Lineage`** 等内置团队，以及一个公开演示用的 **元胞自动机研究** 科研项目（仅供玩法演示，其 AI 生成实验不具学术价值）。
- **需要团队自己配**：你们自己的 AI 账号/API 凭据、团队成员账号、公网/虚拟内网入口与出站代理、你们自己的 Daily News 栏目配置、以及按需选装的 LibreOffice / FFmpeg / LaTeX / GPU 服务器等外围能力。

### Q8：升级代码、搬家目录，或者旧发行实例里“团队门面一直卡在正在选择成员”怎么处理？
直接把下面折叠块丢给宿主机运维 Agent 或 **`Portal 开发`** 处理即可：

<details>
<summary>🤖 人类可跳过｜给 AI Agent 的代码更新、实例搬迁与旧发行入口修复命令</summary>

### 1. 代码更新（保留全部数据，数据库自动更新结构）
```bash
python3 code/scripts/install_tfi_release update-code --instance <实例名>
```

### 2. 同文件系统搬迁实例根目录
```bash
python3 code/scripts/install_tfi_release stop     --instance <实例名>
python3 code/scripts/install_tfi_release relocate --instance <实例名> --target <新规范绝对路径>
python3 code/scripts/install_tfi_release start    --instance <实例名>
```

### 3. 修复旧发行实例中停留在发行冻结状态的普通团队入口
若从较早版本发行包创建的实例出现门面收到消息后一直停在“正在选择成员”、Router 未被唤醒，更新代码后按创建时的原始 seed manifest 执行一次修复（先做好数据库备份）：
```bash
python3 code/scripts/install_tfi_release stop --instance <实例名>
python3 code/scripts/install_tfi_release repair-lineage-events --instance <实例名> \
  --seed-manifest instance/example_instance/seed/manifest.json
python3 code/scripts/install_tfi_release start --instance <实例名>
```
修复仅解除仍处于空冻结状态的普通非定时事件源，不修改账号、对话或定时/手动暂停设置。

</details>

---

**🎉 到这里，你已经掌握了把 TFI Portal 从零带到团队核心生产力的完整路线图！**  
如果在实践中发现了更好玩的 Resident 组合或踩到了新的坑，欢迎随时提 Issue / PR 分享给社区——或者，直接告诉你的 **`Portal 开发`** 团队一起把它改得更好用！
