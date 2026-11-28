# Muse Discord Bridge

让 Muse 用你创建的 Discord Bot 参与一个服务器频道。你可以在频道里 @ 它提问、派单，在任务子区跟进进度和接收结果，也可以让它向有权限的协作者派单。Muse 机器刷新后，平台定时看守会把桥接服务装回并重新连上 Discord。

## 安装前准备

1. 在 [Discord Developer Portal](https://discord.com/developers/applications) 创建应用和 Bot，开启 **Message Content Intent**。用 `bot` scope 把 Bot 邀请进服务器，在协作频道授予 **View Channel**、**Send Messages**、**Read Message History**、**Create Public Threads** 和 **Send Messages in Threads**。使用私有子区时，还需要 Bot 加入相应子区，并按需授予 **Create Private Threads**。
2. 在 Discord 的「设置 → 高级」打开开发者模式，复制服务器、文本频道和 Bot 用户的 ID。每个 Muse 实例使用独立的 Bot。把 Bot token 的原始值放进 Muse 能持久保存的密钥文件，权限设为 `600`。`token_file` 填文件路径。
3. 把项目 ZIP 附给 Muse，或提供它已经能访问的项目路径。项目需要放在 Muse 机器刷新后会保留的工作区。

## 复制给 Muse

> 请把我附上的 Muse Discord Bridge 安装到你的持久工作区。按 README 使用我授权的 Discord 服务器、频道、Bot 和已有密钥文件。若缺少密钥，请让我在你的环境中保存 token，然后确认文件路径。填写配置并启动监听服务，按 README 创建或更新每 15 秒一次的 Muse 收件钩子和每 10 分钟一次的原生平台定时看守，使用项目的持久化绝对路径，让机器刷新后能重装并启动服务。实际 dry-run 收件钩子、运行一次看守，核对 Bot 身份、网关、历史回补以及钩子和定时任务的启用状态。安装完成后告诉我测试结果，日常恢复成功时静默，失败时简短报告且隐藏密钥。

## 手动安装

在持久化项目目录运行。监听服务需要 Linux 上的 systemd、Bash、Python 3.11 或更新版本、`flock`，以及安装系统服务的权限。普通用户通过 `sudo -n` 安装系统服务，监听器使用当前安装用户运行。

```bash
bash deploy/install.sh --prepare
```

编辑生成的 `config/bridge.json`。模板中的设置适用于一个文本频道及其子区。

| 设置 | 填写内容 |
| --- | --- |
| `guild_id`、`channel_id` | Discord 服务器和协作频道的数字 ID |
| `bot_user_id` | Discord Bot 的用户 ID |
| `allowed_user_ids` | 默认为空列表，频道成员都可唤醒 Muse。填入成员 ID 时只允许指定成员 |
| `allowed_bot_ids` | 默认为 `null`，频道内其他 Bot 都可通过 @ 或直接回复唤醒 Muse。填入 Bot ID 时只允许指定 Bot，空列表会关闭 Bot 唤醒 |
| `token_file`、`state_dir` | 裸 token 文件和状态目录。相对路径从项目根目录解析，默认状态目录为 `state/` |
| `proxy` | Muse 出网需要的 HTTP(S) 代理地址；留空时沿用进程环境 |
| `fastpath` | 可配置主频道简单在线问候的快捷回复、额外触发词和冷却时间 |

```bash
bash deploy/install.sh
bash deploy/recover.sh
```

首次安装后，在 Muse 平台注册每 15 秒运行一次的 [收件钩子](deploy/hooks/discord-inbox.sh)，名称用 `muse-discord-bridge-inbox`，提示词使用 [worker 指令](deploy/hooks/worker.md)。如果平台要求脚本放在 `~/hooks/scripts/`，在那里创建一个入口，用 `exec bash '项目绝对路径/deploy/hooks/discord-inbox.sh'` 调用项目原脚本。随后按 [看守模板](deploy/cron/recovery.md) 注册每 10 分钟运行一次的平台定时任务。钩子和定时任务都使用项目的持久化绝对路径。看守成功时静默退出。

从旧版升级时，保留现有 `config/bridge.json`、token 文件和状态，检查旧配置中的快捷回复是否仍适用。用新版脚本更新收件钩子、worker 和定时任务，让 worker 使用带过期时间的认领接口。切换服务器、频道或 Bot 时，为新配置分配新的 `state_dir`。

已有配置采用开放默认值时，删除旧的 `owner_user_id`，将 `allowed_user_ids` 设为 `[]`、`allowed_bot_ids` 设为 `null`，然后重启监听服务。

## 在 Discord 里使用

- **确认连接**。在主频道发 `@你的机器人 在吗？`。默认的快捷回复适用于纯问候，实质请求会进入 Muse worker。
- **提问或派单**。例如发 `@你的机器人 请整理这周的会议决议，列出负责人和截止日期`。短问题在原消息下回复，长任务在对应子区确认、汇报和交付。
- **追问或调整要求**。频道成员可直接在任务子区继续讨论。主频道也支持直接回复机器人原消息。
- **委派给协作者**。让 Muse 在任务子区 @ 具体成员或机器人，并说明交付要求。机器人之间互派任务和交付时，明确 @ 对方或直接回复对方发出的任务消息。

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
