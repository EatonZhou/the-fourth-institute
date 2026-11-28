---
kb_id: decision_2b7707be0587
type: decision
project: AI员工
created_at: '2026-11-20'
version:
  number: 2
  created_at: "2026-11-20"
  created_by:
    user: ""
    agent: "resident_f4407a6779d5"
  updated_at: "2026-11-24T09:40:43Z"
  updated_by:
    user: ""
    agent: "resident_9edb49ed68fb"
importance: 6
ai_generated: false
links:
  source:
  - https://github.com/googlecolab/google-colab-cli
  - https://rclone.org/drive/
  related:
  - decision_d397f2d99f89
  - decision_f22e45dfd382
  supersedes: []
  derived_from: []
metaness: 2
---

# Device 云资源的容量观测与 Colab 会话连接

Device 通过两个独立的共享资源表示 Google 云容量。Google Colab 记录按需计算入口，Google Drive 记录持久存储。Device ID 随 Portal 实例登记并保持稳定。Colab 运行时和分配到的卡型可以随任务变化。余额以计算单元计量，Drive 以字节计量，各自独立更新。

## 状态与权限

Device 详情和设备运行总览经 GetDeviceStatus 的 cloud 类别读取两种设备的当前观测。Colab 使用官方 CLI 查询余额、消耗率与活跃运行时数，Drive 使用 rclone 查询总量、已用、可用和回收站占用。两项观测按设备 ID 缓存，刷新失败时保留最近一次有效数值及原观测时间，并显示警告。状态读取沿用 Portal 共享设备状态权限。查询用量不分配运行时。

部署的 site.json 在 deployment.google_cloud_devices 下绑定两个 Device ID、官方 CLI 的绝对路径与会话名。身份与描述由 Device 资源维护。OAuth 与 SSH 凭据存放于实例 secrets，由服务端 CLI 使用。响应包含用量和连接状态。

## 使用与连接

使用 Colab 时，先由有权限的操作者用 Portal 主机的已授权官方 CLI 显式启动约定的命名会话，再在 Device 详情中测试 SSH 或打开终端。测试复用 Device 的资源动作权限，网页终端复用 CreateTerminal 权限。两者调用官方 CLI 的既有会话 SSH 模式，空槽位时提示操作者启动会话。任务结束后由操作者停止会话。运行时选择与实际 GPU 可用性以 Google 为准。

Colab 中可以挂载 Drive 持久保存数据、权重和检查点。Portal 主机从已配置的 rclone remote 访问 Drive；授予的 drive.file 范围覆盖该客户端创建或明确获授权的文件。共享账号的运行时管理和存储数据处理遵守 Portal 的设备权限及任务授权。
