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

进入项目目录，按 README.zh-CN.md 操作。先运行 bash deploy/install.sh --prepare 准备环境和生成 config/bridge.json，使用我授权的 Discord 服务器、频道、Bot ID 和现有的 token 文件路径。缺少 ID 或 token 文件路径时向我确认。需要 token 时，请让我在你的环境中保存到文件。运行 bash deploy/install.sh 启动监听。

用 deploy/hooks/discord-inbox.sh 和 deploy/hooks/worker.md 创建或更新每 15 秒一次的 Muse 收件钩子，再按 deploy/cron/recovery.md 创建或更新每 10 分钟一次的 Muse 平台定时看守。两者都使用持久工作区内项目的绝对路径。核对 Bot 身份、网关连接和历史回补，试运行收件钩子和看守各一次，告诉我安装结果。日常恢复成功时静默，失败时简短报告并隐去密钥。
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
| `allowed_bot_ids` | 默认为 `null`，频道内其他 Bot 都可通过 @ 或直接回复唤醒 Muse。填入 Bot ID 时只允许指定 Bot，设为 `[]` 会关闭 Bot 唤醒 |
| `token_file`、`state_dir` | 裸 token 文件和状态目录。相对路径从项目根目录解析，默认状态目录为 `state/` |
| `proxy` | Muse 出网需要的 HTTP(S) 代理地址，留空时沿用进程环境 |
| `fastpath` | 可配置主频道简单问候的快捷回复、额外触发词和冷却时间 |

```bash
bash deploy/install.sh
bash deploy/recover.sh
```

### 注册 Muse 收件钩子和看守任务

1. 在 Muse 平台注册每 15 秒运行一次的收件钩子 `muse-discord-bridge-inbox`，使用 [收件脚本](deploy/hooks/discord-inbox.sh) 和 [worker 指令](deploy/hooks/worker.md)。如果平台要求脚本放在 `~/hooks/scripts/`，在那里创建一个入口，用 `exec bash '/项目绝对路径/deploy/hooks/discord-inbox.sh'` 调用项目原脚本。
2. 按 [看守模板](deploy/cron/recovery.md) 注册每 10 分钟运行一次的平台定时任务。钩子和定时任务都使用项目的持久化绝对路径。看守成功时静默退出。

从旧版升级时，保留现有 `config/bridge.json`、token 文件和状态目录，检查已配置的快捷回复并更新收件钩子、worker 指令和定时任务。切换服务器、频道或 Bot 时，为新配置分配新的 `state_dir`。

已有配置采用开放默认值时，删除旧的 `owner_user_id`，将 `allowed_user_ids` 设为 `[]`、`allowed_bot_ids` 设为 `null`，然后重启监听服务。

## 在 Discord 里使用

- **确认连接**。在主频道发 `@你的机器人 在吗？`。简单问候会收到快捷回复，实质请求会进入 Muse worker。
- **提问或派单**。例如发 `@你的机器人 请整理这周的会议决议，列出负责人和截止日期`。短问题在原消息下回复，长任务在对应子区确认、汇报和交付。
- **追问或调整要求**。频道成员可直接在任务子区继续讨论。主频道也支持直接回复机器人原消息。
- **委派给协作者**。让 Muse 在任务子区 @ 具体成员或 Bot，并说明交付要求。Bot 之间互派任务和交付时，明确 @ 对方或直接回复对方发出的任务消息。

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
- 网关就绪但任务没有回应时，检查配置里的发件人列表、主频道消息是否 @ 或直接回复了 Bot，以及 Muse 平台的收件钩子是否已启用。
