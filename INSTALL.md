# 安装

Windows 11 x64 用户双击 `TheFourthInstitute-Setup-x64.exe` 即可安装；完成后自动从示例实例创建默认实例、启动服务并打开 Portal 网页。详见 [Windows 预览安装说明](code/scripts/windows/README.md)，包括联网依赖、长路径授权、账号配置、日志位置与当前验证范围。

在 Linux 上，从已解压的发行包安装时，进入含有 `manifest.json` 的目录，使用 Python 3.12 或以上版本：

```bash
python3 code/scripts/tfi_release_install.py create \
  --engineering manifest.json --name my_portal
python3 code/scripts/tfi_release_install.py first-admin --instance my_portal --username yourname
```

安装器会在解压目录旁准备运行代码和依赖，原发行包内容可继续用于校验和安装。安装成功后打开首管命令给出的邀请链接文件，用其中的链接设置密码并登录。默认监听本机回环地址。

在 Linux 上从源码仓库构建并安装时，在仓库根目录执行：

```bash
python3 prepare_install.py --platform linux
python3 code/scripts/tfi_release_install.py create \
  --engineering .build/example_instance-linux/engineering/manifest.json --name my_portal
python3 code/scripts/tfi_release_install.py first-admin --instance my_portal --username yourname
```

- 应用源码位于 `code/`；最小种子源位于 `instance/example_instance/source/`；构建和发布生成 `instance/example_instance/seed/`（不提交 Git），代码目录中不放任何实例的数据。
- `prepare_install.py` 校验发布内容，在当前代码目录生成浏览器资源，再用这份代码组装安装工程。安装器会核对两边的文件和执行权限。
- 实例根目录默认在代码目录之外的用户数据目录（Linux `~/.local/share/tfi/instances/<名称>`），登记在 `~/.config/tfi/instances.json`。
- 运行环境与 PostgreSQL、NATS 等程序准备在代码旁的 `dependencies/`，由使用这份代码的实例共用。

启动、停止、修改端口、代码更新和退役等完整说明见 [安装器说明](code/INSTALL.md)。

最小种子包含 Portal 正式知识正文与项目目录。可选案例创建元胞自动机研究项目，并提供可离线运行的连续元胞自动机脚本与说明；研究历史、帧、PDF、源站团队、账号、授权与投影构建包均不导入。安装通过当前领域 owner 初始化空库，默认启用权限系统；用户首次注册、配置执行账号后创建自己的团队。`prepare_install.py` 验证并生成安装文件，源正文缺失、变更或夹带未声明文件时停止构建。

## 可选的手机助手和群聊

在包含社区配置功能的主分支构建中，首次安装不会启动 Telepus。管理员打开 **Portal 管理 → Telepus**，选择 Telegram 或微信，按页面指引启用。每位用户在 **个人设置 → Telepus** 绑定本人。无需预建名为 Telepus 的团队或面板。

公开标签 v1.1.0 未包含后续的 Telegram 群聊同步、值守与本站配置入口。使用前请核对所用发行内容。详见 [Telepus 接入、升级与故障恢复](code/INSTALL.md#telepus)。
