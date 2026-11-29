# Muse Discord Bridge

[English](README.md) · **简体中文**

让 Muse 用你创建的 Discord Bot 参与一个服务器频道。你可以在频道里 @ 它提问、派单，在任务子区跟进进度和接收结果，也可以让它向协作者派单。Muse 机器刷新后，平台定时看守会恢复桥接服务并重新连上 Discord。

## 复制给 Muse

复制整段提示词即可。里面包含 Muse 下载项目所需的公开仓库地址。

```text
请在你的持久工作区安装 Muse Discord Bridge。首次安装时，进入持久工作区并运行下面的命令。

git clone https://github.com/yangwu91/muse-discord-bridge.git

如果没有 Git，就下载 https://github.com/yangwu91/muse-discord-bridge/archive/refs/heads/main.zip 并解压到持久工作区。

已有安装时，从同一仓库获取新版文件，在原项目目录中更新，保留配置、token 文件和状态目录。

进入项目目录，按 README.zh-CN.md 操作。先运行 bash deploy/install.sh --prepare 准备环境和生成 config/bridge.json，使用我授权的 Discord 服务器、频道、Bot ID 和现有的 token 文件路径。缺少 ID 或 token 文件路径时向我确认。需要 token 时，请让我在你的环境中保存到文件。

把守护部署作为安装的一部分。运行 bash deploy/install.sh 安装、启用并启动系统级服务 muse-discord-bridge.service。Muse 整机替换时可能清掉这个服务定义。在 Muse 平台自带的调度器中，创建或更新能跨机器刷新保留的 muse-discord-bridge-recovery，每 10 分钟运行一次（*/10 * * * *）。按 deploy/cron/recovery.md 填写任务正文，用 Bash 调用持久工作区里 deploy/recover.sh 的绝对路径。确认服务和平台任务都已启用，手动运行一次已保存的看守，核对退出码 0、网关心跳和历史回补。日常检查和恢复成功时静默，重试失败或致命配置问题按原因只报一次，报告时隐去密钥。

用项目的绝对路径、deploy/hooks/discord-inbox.sh 和最新版 deploy/hooks/worker.md 创建或更新每 15 秒一次的 Muse 收件钩子，启用其中的提及回执和任务排队规则。试运行钩子、核对 Bot 身份，并告诉我安装和守护验收结果。
```

## 安装前准备

1. 在 [Discord Developer Portal](https://discord.com/developers/applications) 创建应用和 Bot，开启 **Message Content Intent**。用 `bot` scope 把 Bot 邀请进服务器，在协作频道授予 **View Channel**、**Send Messages**、**Read Message History**、**Create Public Threads** 和 **Send Messages in Threads**。使用私有子区时，让 Bot 加入所需子区，需要创建时再授予 **Create Private Threads**。
2. 在 Discord 的「设置 → 高级」打开开发者模式，复制服务器、文本频道和 Bot 用户的 ID。每个 Muse 实例使用独立的 Bot。
3. 把 Bot token 的原始值放进 Muse 能跨机器刷新保存的文件，权限设为 `600`。`token_file` 填文件路径。

## 手动安装

在 Muse 机器的持久工作区中克隆项目，然后进入项目目录。

```bash
git clone https://github.com/yangwu91/muse-discord-bridge.git
cd muse-discord-bridge
```

也可以[下载 ZIP](https://github.com/yangwu91/muse-discord-bridge/archive/refs/heads/main.zip)，解压到持久工作区后进入解压出的项目目录。

监听服务需要 Linux 上的 systemd、Bash、Python 3.11 或更新版本、`flock`，以及安装系统服务的权限。普通用户通过 `sudo -n` 安装系统服务，监听器使用当前安装用户运行。

```bash
bash deploy/install.sh --prepare
```

编辑生成的 `config/bridge.json`。模板中的设置适用于一个文本频道及其子区。

| 设置 | 填写内容 |
| --- | --- |
| `guild_id`、`channel_id` | Discord 服务器和协作频道的数字 ID |
| `bot_user_id` | Discord Bot 的用户 ID |
| `allowed_user_ids` | 默认为 `[]`，频道成员都可唤醒 Muse。填入成员 ID 时只允许指定成员 |
| `allowed_bot_ids` | 默认为 `null`，频道内其他 Bot 可通过 @、`@everyone` 或直接回复唤醒 Muse。填入 Bot ID 时只允许指定 Bot，设为 `[]` 会关闭 Bot 唤醒 |
| `token_file`、`state_dir` | 裸 token 文件和状态目录。相对路径从项目根目录解析，默认状态目录为 `state/` |
| `proxy` | Muse 出网需要的 HTTP(S) 代理地址，留空时沿用进程环境 |
| `fastpath` | 可配置主频道简单问候的快捷回复、额外触发词和冷却时间 |

### 搭建守护

Muse 整机替换时，监听进程会停止，`/etc/systemd/system/` 里的服务定义可能丢失，虚拟环境也可能需要重建。源码、配置、状态目录和独立的 token 文件都使用能跨刷新保留的路径。systemd 负责监听进程崩溃后的重启，Muse 平台定时任务在整机替换后负责把服务装回去。

1. 在项目目录运行 `bash deploy/install.sh` 安装**系统级**服务。脚本准备虚拟环境，按实际路径和运行用户生成 [systemd unit](deploy/systemd/muse-discord-bridge.service)，重新加载 systemd，启用并启动 `muse-discord-bridge.service`。服务通过 `Restart=always` 自动重启，随 `default.target` 启动。
2. 在 **Muse 平台自带的调度器**中查找 `muse-discord-bridge-recovery`，已有就更新，缺失就创建。频率设为每 10 分钟一次（`*/10 * * * *`），按 [看守模板](deploy/cron/recovery.md) 填写任务正文。命令用 `bash '/项目绝对路径/deploy/recover.sh'`，把路径换成持久工作区中的实际路径。
3. 用 `systemctl is-enabled muse-discord-bridge.service` 确认服务为 `enabled`，在 Muse 调度器里确认任务已启用，再手动运行一次已保存的任务。退出码 `0` 表示健康或恢复成功，静默结束。退出码 `1` 报告恢复失败，`2` 报告需要处理的致命问题。同一个原因在恢复前只报告一次。

`deploy/recover.sh` 用锁避免重复恢复，按需重建虚拟环境和服务，并启动监听器。就绪核验会比对当前 systemd 进程的 PID 和 InvocationID，检查网关心跳以及状态里的 `ready=true` 和 `history_ready=true`。可以在独立的测试安装中模拟 unit 缺失，运行平台任务，确认它能重建服务并恢复网关健康。

### 注册 Muse 收件钩子

在 Muse 平台注册每 15 秒运行一次的收件钩子 `muse-discord-bridge-inbox`，使用项目的绝对路径、[收件脚本](deploy/hooks/discord-inbox.sh) 和 [worker 指令](deploy/hooks/worker.md)。如果平台要求脚本放在 `~/hooks/scripts/`，在那里创建一个入口，用 `exec bash '/项目绝对路径/deploy/hooks/discord-inbox.sh'` 调用项目原脚本。

从旧版升级时，保留现有 `config/bridge.json`、token 文件和状态目录，检查已配置的快捷回复并更新收件钩子、worker 指令和定时任务。切换服务器、频道或 Bot 时，为新配置分配新的 `state_dir`。

已有配置采用开放默认值时，删除旧的 `owner_user_id`，将 `allowed_user_ids` 设为 `[]`、`allowed_bot_ids` 设为 `null`，然后重启监听服务。

## 在 Discord 里使用

- **确认连接**。在主频道发 `@你的机器人 在吗？`。简单问候会收到快捷回复，实质请求会进入 Muse worker。
- **提问或派单**。例如发 `@你的机器人 请整理这周的会议决议，列出负责人和截止日期`。Discord 的 `@everyone` 同样会触发。短问题在原消息下回复，长任务在对应子区汇报和交付。
- **追问或调整要求**。频道成员可直接在任务子区继续讨论。主频道也支持直接回复机器人原消息。
- **委派给协作者**。让 Muse 在任务子区 @ 具体成员或 Bot，并说明交付要求。Bot 之间互派任务和交付时，明确 @ 对方或直接回复对方发出的任务消息。

被 @ 后，Muse 会先检查已有任务，需要回执时在原讨论回复。能开始就直接着手，回复「收到，〈任务名〉开始」。确实被阻塞时，Muse 会把新任务排队，说明在等什么及预计解除时间。时间暂不确定时，给出下次检查时间。收到新的通知时回复「收到」。

Muse 会读完对方的回执，再对照被回复的消息、任务记录和讨论中已确认的安排。对方只是确认收到或复述已知信息时，静默签收。确有新增事实、变更、问题或要求时，再处理新增内容。

刚安装时从当前时间开始接收。已运行的安装会在重连后尝试补收主频道、可见的活跃子区、公开归档子区及 Bot 已加入的私有归档子区。离线期间已删除或失去读取权限的消息可能无法补收。任务响应时间取决于 Muse worker。

### 命令行

在项目根目录运行。下面的 `CHANNEL_ID`、`MESSAGE_ID` 和 `RECIPIENT_ID` 都换成实际数字 ID。Discord 命令返回 HTTP 状态和 JSON 数据。

```bash
.venv/bin/python src/discord_api.py me
.venv/bin/python src/discord_api.py messages "$CHANNEL_ID" 5
.venv/bin/python src/discord_api.py post "$CHANNEL_ID" '进度更新'
.venv/bin/python src/discord_api.py reply "$CHANNEL_ID" "$MESSAGE_ID" '收到'
.venv/bin/python src/discord_api.py mthread "$CHANNEL_ID" "$MESSAGE_ID" '任务讨论'
.venv/bin/python src/discord_api.py post "$CHANNEL_ID" --mention "$RECIPIENT_ID" -- "<@$RECIPIENT_ID> 请整理会议决议"
```

## 排查

- `systemctl status muse-discord-bridge.service` 查看服务状态，`journalctl -u muse-discord-bridge.service -n 50 --no-pager` 查看日志。
- 在配置的状态目录查看 `gateway_status.json`。正常时 `ready` 和 `history_ready` 都为 `true`。`4004` 指向 Bot token，`4013` 或 `4014` 指向 Gateway intents。修正后用 `systemctl restart muse-discord-bridge.service` 重启。
- 网关就绪但任务没有回应时，检查配置里的发件人列表、主频道消息是否 @ 或直接回复了 Bot，以及 Muse 平台的收件钩子是否已启用并采用新版 worker 指令。
