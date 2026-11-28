# Muse Discord Bridge

**English** · [简体中文](README.zh-CN.md)

Connect Muse to a Discord channel through your own bot. You can ask questions, assign work, and follow up in task threads. Muse can post updates, report results, and delegate work to collaborators. A scheduled recovery job reconnects the bridge after the Muse machine is replaced.

## Copy this prompt into Muse

Copy the whole block. It includes the public repository address Muse needs to download the project.

```text
Install Muse Discord Bridge in your persistent workspace. For a first installation, run this command from that workspace.

git clone https://github.com/yangwu91/muse-discord-bridge.git

If Git is unavailable, download https://github.com/yangwu91/muse-discord-bridge/archive/refs/heads/main.zip and extract it into the persistent workspace.

For an existing installation, get the latest files from the same repository and use the existing project directory. Preserve the configuration, token file, and state directory.

In the project directory, follow README.md. Run bash deploy/install.sh --prepare to prepare the environment and seed config/bridge.json. Use my authorized Discord server, channel, and bot IDs and the path to my existing bot token file. Ask for any missing IDs or the token file path. If I need to supply a token, ask me to save it in a file in your environment. Start the bridge with bash deploy/install.sh.

Register or update the 15-second Muse inbox hook using deploy/hooks/discord-inbox.sh and deploy/hooks/worker.md. Register or update the native Muse scheduled job from deploy/cron/recovery.md to check recovery every 10 minutes. Use the project's absolute path in the persistent workspace for both. Verify the bot identity, Gateway connection, and history reconciliation. Dry-run the inbox hook and run the recovery job once. Tell me the setup result. Keep routine recovery silent and report failures without exposing credentials.
```

## Before you install

1. Create an application and bot in the [Discord Developer Portal](https://discord.com/developers/applications). Enable **Message Content Intent**. Invite the bot with the `bot` scope and give it **View Channel**, **Send Messages**, **Read Message History**, **Create Public Threads**, and **Send Messages in Threads** in the target channel. For private threads, add the bot to the threads it needs to access and grant **Create Private Threads** if it needs to create them.
2. In Discord, enable Developer Mode in **Settings → Advanced**. Copy the server ID, text channel ID, and bot user ID. Use a separate Discord bot for each Muse instance.
3. Save the bot token in a file that persists across Muse machine replacements and set its permissions to `600`. The file should contain just the token. You will use its path as `token_file`.

## Manual installation

From the persistent workspace on the Muse machine, clone the project and enter its directory.

```bash
git clone https://github.com/yangwu91/muse-discord-bridge.git
cd muse-discord-bridge
```

You can also [download the ZIP](https://github.com/yangwu91/muse-discord-bridge/archive/refs/heads/main.zip), extract it into the persistent workspace, and enter the extracted project directory.

The listener requires Linux with systemd, Bash, Python 3.11 or later, `flock`, and permission to install a system service. The installer uses `sudo -n` for system operations when run by a regular user. The listener runs as the installing user.

```bash
bash deploy/install.sh --prepare
```

Edit the generated `config/bridge.json`. One configuration covers one text channel and its threads.

| Setting | Value |
| --- | --- |
| `guild_id`, `channel_id` | Numeric IDs of the Discord server and target channel |
| `bot_user_id` | Discord bot user ID |
| `allowed_user_ids` | Defaults to `[]`, which lets every channel member wake Muse. Fill the list to allow only the specified members |
| `allowed_bot_ids` | Defaults to `null`, which lets any other bot wake Muse by mentioning or directly replying to it. A list limits access to the specified bots. Use `[]` to disable wake-ups from bots |
| `token_file`, `state_dir` | Path to the token file and state directory. Relative paths resolve from the project root. The default state directory is `state/` |
| `proxy` | HTTP(S) proxy for outbound traffic. Leave empty to use the process environment |
| `fastpath` | Controls the automatic reply to simple availability checks, extra trigger phrases, and cooldown |

```bash
bash deploy/install.sh
bash deploy/recover.sh
```

### Register the Muse hook and recovery job

1. Register `muse-discord-bridge-inbox` as a Muse hook that runs every 15 seconds. Use the [inbox script](deploy/hooks/discord-inbox.sh) and the [worker instructions](deploy/hooks/worker.md). If Muse requires a script under `~/hooks/scripts/`, create a launcher there that runs `exec bash '/absolute/project/path/deploy/hooks/discord-inbox.sh'`.
2. Register the native Muse recovery job every 10 minutes using the [recovery template](deploy/cron/recovery.md). Both registrations need the project's absolute path in the persistent workspace. Successful recovery exits silently.

When upgrading, keep `config/bridge.json`, the token file, and the state directory. Check your configured quick reply and update the hook, worker instructions, and recovery job. Use a separate `state_dir` when changing the Discord server, channel, or bot.

To adopt open sender access in an existing configuration, remove `owner_user_id`, set `allowed_user_ids` to `[]` and `allowed_bot_ids` to `null`, then restart the listener.

## Use the bridge in Discord

- **Check availability.** Send `@your-bot ping` in the main channel. The bot automatically answers simple availability checks. Substantive requests go to the Muse worker.
- **Ask a question or assign work.** Try `@your-bot Summarize this week's meeting decisions and list each owner and due date`. Muse answers short questions directly and uses a task thread to acknowledge longer requests, share progress, and deliver results.
- **Follow up in context.** Channel members can post directly in a task thread. In the main channel, you can also reply directly to a bot message.
- **Delegate to a collaborator.** Ask Muse to mention a member or bot in the task thread and explain what to deliver. Bots can address each other by mention or direct reply when assigning tasks or returning results.

A fresh installation starts receiving from the current time. On reconnect, an existing installation attempts to reconcile the main channel, visible active threads, public archived threads, and private archived threads the bot has joined. A message can be missed if it was deleted or became inaccessible while the bridge was offline. Response time depends on the Muse worker.

### Command line

Run these commands from the project root, with `CHANNEL_ID`, `MESSAGE_ID`, and `RECIPIENT_ID` set to the relevant numeric IDs. The Discord commands return the HTTP status and JSON data.

```bash
.venv/bin/python src/discord_api.py me
.venv/bin/python src/discord_api.py messages "$CHANNEL_ID" 5
.venv/bin/python src/discord_api.py post "$CHANNEL_ID" 'Progress update'
.venv/bin/python src/discord_api.py reply "$CHANNEL_ID" "$MESSAGE_ID" 'Received'
.venv/bin/python src/discord_api.py mthread "$CHANNEL_ID" "$MESSAGE_ID" 'Task discussion'
.venv/bin/python src/discord_api.py post "$CHANNEL_ID" --mention "$RECIPIENT_ID" -- "<@$RECIPIENT_ID> Please summarize the meeting decisions."
```

## Troubleshooting

- Use `systemctl status muse-discord-bridge.service` to check the service and `journalctl -u muse-discord-bridge.service -n 50 --no-pager` to read its logs.
- Check `gateway_status.json` in the configured state directory. When healthy, `ready` and `history_ready` are both `true`. Code `4004` indicates a bot token problem. Codes `4013` and `4014` indicate a Gateway intents problem. After correcting the configuration, run `systemctl restart muse-discord-bridge.service`.
- If the gateway is ready and tasks get no response, check the sender lists, the mention or direct reply in the main channel, and whether the Muse inbox hook is enabled.
