#!/usr/bin/env python3
"""Receive Discord events, reconcile offline history, and persist the Muse inbox."""
import asyncio
import json
import platform
import random
import re
import time
from datetime import datetime
from urllib.parse import urlencode, urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from bridge_config import BridgeConfig, load_config, read_token
from bridge_state import Inbox, read_json
from discord_api import THREAD_TYPES, DiscordAPI, DiscordHTTPError, message_body

FATAL_CLOSE_CODES = {4004, 4010, 4011, 4012, 4013, 4014}
NEW_SESSION_CLOSE_CODES = {4007, 4009, 1000, 1001}
DISCORD_EPOCH_MS = 1420070400000
HISTORY_INTERVAL = 600
HISTORY_RETRY = 60
HISTORY_OVERLAP = 30
FAST_REPLY_GRACE = 30
MESSAGE_TYPES = {0, 19}  # Default messages and replies.
PRESENCE_PHRASES = {
    "", "在吗", "在么", "在不在", "在线吗", "在线了吗", "在线",
    "能收到吗", "能收到消息吗", "收到吗", "听得到吗",
    "大家都在线了吗", "都在线了吗", "大家在线吗",
    "测试", "test", "ping", "你好", "您好", "hi", "hello", "嗨", "hey",
}
PUNCTUATION = re.compile(r"[\s？?！!。～、…·,，.：:；;\"'“”‘’（）()【】\[\]]+")


def snowflake_at(seconds: float) -> int:
    return (int(seconds * 1000) - DISCORD_EPOCH_MS) << 22


def normalize_presence(content: str, bot_id: str) -> str:
    text = content.replace(f"<@{bot_id}>", "").replace(f"<@!{bot_id}>", "")
    return PUNCTUATION.sub("", text).lower()


def to_record(message: dict, cfg: BridgeConfig, *, backfilled: bool = False) -> dict | None:
    author = message.get("author") or {}
    author_id = str(author.get("id"))
    if author_id == cfg.bot_user_id or message.get("type", 0) not in MESSAGE_TYPES:
        return None
    channel = str(message["channel_id"])
    in_thread = channel != cfg.channel_id
    reference = message.get("message_reference") or {}
    referenced = message.get("referenced_message") or {}
    return {
        "id": str(message["id"]),
        "channel_id": channel,
        "parent_id": cfg.channel_id if in_thread else None,
        "is_thread": in_thread,
        "author_id": author_id,
        "author_name": author.get("username"),
        "author_bot": bool(author.get("bot") or message.get("webhook_id")),
        "content": message.get("content") or "",
        "mentions": [str(item["id"]) for item in message.get("mentions", [])],
        "mention_everyone": message.get("mention_everyone") is True,
        "reply_to": reference.get("message_id"),
        "reply_author_id": (referenced.get("author") or {}).get("id"),
        "has_extra": any(message.get(key) for key in (
            "attachments", "embeds", "sticker_items", "poll", "message_snapshots", "components",
        )),
        "timestamp": message.get("timestamp"),
        "backfilled": backfilled,
    }


def route_message(record: dict, cfg: BridgeConfig, presence: set[str]) -> str:
    author = record["author_id"]
    broadcast = record.get("mention_everyone", False)
    addressed = (
        broadcast
        or cfg.bot_user_id in record["mentions"]
        or record["reply_author_id"] == cfg.bot_user_id
    )
    if record["author_bot"]:
        allowed_bots = cfg.allowed_bot_ids
        if not addressed or (allowed_bots is not None and author not in allowed_bots):
            return "ignore"
    elif cfg.allowed_user_ids and author not in cfg.allowed_user_ids:
        return "ignore"
    if record["is_thread"]:
        return "worker"
    if not addressed:
        return "ignore"
    if (
        cfg.fastpath_enabled
        and not broadcast
        and not record["reply_to"]
        and not record["has_extra"]
        and set(record["mentions"]) == {cfg.bot_user_id}
        and normalize_presence(record["content"], cfg.bot_user_id) in presence
    ):
        return "presence"
    return "worker"


def archived_threads(
    api: DiscordAPI, cfg: BridgeConfig, after: int, *, private: bool,
):
    route = f"/channels/{cfg.channel_id}"
    route += "/users/@me/threads/archived/private" if private else "/threads/archived/public"
    params = {"limit": 100}
    while True:
        page = api.get(f"{route}?{urlencode(params)}")
        threads = page["threads"]
        for thread in threads:
            archived_at = datetime.fromisoformat(
                thread["thread_metadata"]["archive_timestamp"].replace("Z", "+00:00")
            ).timestamp()
            if snowflake_at(archived_at) > after:
                yield thread
            elif not private:  # Public pages are ordered by archive timestamp.
                return
        if not page["has_more"] or not threads:
            return
        last = threads[-1]
        before = last["id"] if private else last["thread_metadata"]["archive_timestamp"]
        if params.get("before") == before:
            raise GatewaySetupError("Discord archived thread cursor did not advance")
        params["before"] = before


def channel_history(api: DiscordAPI, channel: str, after: int, before: int):
    while before > after:
        page = api.get(f"/channels/{channel}/messages?before={before}&limit=100")
        for message in page:
            if int(message["id"]) > after:
                yield message
        if len(page) < 100:
            return
        oldest = int(page[-1]["id"])
        if oldest >= before:
            raise GatewaySetupError("Discord message history cursor did not advance")
        before = oldest


def fetch_history(api: DiscordAPI, cfg: BridgeConfig, after: int, before: int) -> list[dict]:
    target = api.get(f"/channels/{cfg.channel_id}")
    if target.get("guild_id") != cfg.guild_id or target.get("type") not in {0, 5}:
        raise GatewaySetupError("channel_id must identify a text or announcement channel in guild_id")
    threads = set()
    active = api.get(f"/guilds/{cfg.guild_id}/threads/active")
    threads.update(thread["id"] for thread in active["threads"]
                   if thread["parent_id"] == cfg.channel_id)
    threads.update(thread["id"] for thread in archived_threads(api, cfg, after, private=False))
    if target["type"] == 0:
        threads.update(thread["id"] for thread in archived_threads(api, cfg, after, private=True))
    messages = list(channel_history(api, cfg.channel_id, after, before))
    for channel in sorted(threads, key=int):
        try:
            messages.extend(channel_history(api, channel, after, before))
        except DiscordHTTPError as exc:
            if exc.status not in {403, 404}:
                raise
            # A thread can be deleted or become inaccessible during the scan.
    return sorted(messages, key=lambda item: int(item["id"]))


class Disconnected(Exception):
    """The gateway connection ended and must be reopened."""


class GatewaySetupError(RuntimeError):
    """Discord returned a configuration or protocol error."""


class WrongBot(GatewaySetupError):
    """The configured bot ID and authenticated bot differ."""


class FatalGateway(Disconnected):
    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f"gateway fatal close code {code}")


def error_detail(exc: Exception) -> str:
    if isinstance(exc, (Disconnected, DiscordHTTPError, GatewaySetupError)):
        return str(exc)
    return type(exc).__name__


class Gateway:
    def __init__(self, cfg: BridgeConfig, inbox: Inbox, token: str) -> None:
        self.cfg = cfg
        self.inbox = inbox
        self.token = token
        self.api = DiscordAPI(cfg, token)
        self.base_url: str | None = None
        self.resume_url: str | None = None
        self.session_id: str | None = None
        self.seq: int | None = None
        self.received_seq: int | None = None
        self.acked = True
        self.backoff = 5
        self.connected = False
        self.parents: dict[str, str | None] = {}
        with inbox.lock():
            self.seen_ids = set(inbox.records())
        state = read_json(inbox.status)
        cursor = state.get("history_after") or state.get("seen_hwm")
        self.history_after = int(cursor) if cursor else snowflake_at(time.time())
        self.reconcile_requested = asyncio.Event()
        self.inbox.update_status(history_after=str(self.history_after))
        self.presence = PRESENCE_PHRASES | {
            normalize_presence(phrase, cfg.bot_user_id) for phrase in cfg.fastpath_presence_phrases
        }
        self.last_presence = float("-inf")
        self.fast_reply: asyncio.Task | None = None

    def reset_session(self) -> None:
        self.session_id = self.resume_url = self.seq = self.received_seq = None
        self.parents.clear()

    async def run(self) -> None:
        catch_up = asyncio.create_task(self.reconcile())
        try:
            while True:
                try:
                    if self.base_url is None:
                        try:
                            info = await asyncio.to_thread(self.api.get, "/gateway/bot")
                        except DiscordHTTPError as exc:
                            if exc.status == 401:
                                raise FatalGateway(4004) from exc
                            raise
                        self.base_url = info["url"]
                    await self.session()
                except (FatalGateway, WrongBot) as exc:
                    self.connected = False
                    self.inbox.update_status(
                        ready=False, history_ready=False,
                        fatal_close_code=getattr(exc, "code", None),
                        login_failed=getattr(exc, "code", None) == 4004,
                        configuration_error=str(exc) if isinstance(exc, WrongBot) else None,
                    )
                    print(f"{exc}; waiting for a token change or a restart", flush=True)
                    await self.wait_for_token_change()
                except Exception as exc:
                    self.connected = False
                    detail = error_detail(exc)
                    self.inbox.update_status(ready=False, history_ready=False, connection_error=detail)
                    print(f"gateway disconnected: {detail}", flush=True)
                    await asyncio.sleep(self.backoff + random.random())
                    self.backoff = min(self.backoff * 2, 300)
        finally:
            catch_up.cancel()
            await asyncio.gather(catch_up, return_exceptions=True)

    async def wait_for_token_change(self) -> None:
        while True:
            await asyncio.sleep(60)
            token = read_token(self.cfg.token_file)
            if token and token != self.token:
                self.token = token
                self.api = DiscordAPI(self.cfg, token)
                self.base_url = None
                self.reset_session()
                self.inbox.update_status(
                    fatal_close_code=None, login_failed=False, configuration_error=None,
                )
                return

    async def session(self) -> None:
        url = self.resume_url or self.base_url
        parsed = urlsplit(url)
        if parsed.scheme != "wss" or not (parsed.hostname or "").endswith(".discord.gg"):
            raise GatewaySetupError("Discord returned an unexpected Gateway URL")
        try:
            async with connect(
                url + "?v=10&encoding=json", max_size=None, proxy=self.cfg.proxy or True,
                close_timeout=5,
            ) as ws:
                hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                if hello.get("op") != 10:
                    raise Disconnected("expected a Gateway Hello")
                interval = hello["d"]["heartbeat_interval"] / 1000
                self.inbox.update_status(heartbeat_timeout=max(120, 3 * interval))
                self.acked = True
                if self.session_id:
                    await ws.send(json.dumps({
                        "op": 6, "d": {
                            "token": self.token, "session_id": self.session_id, "seq": self.seq,
                        },
                    }))
                else:
                    await ws.send(json.dumps({
                        "op": 2, "d": {
                            "token": self.token, "intents": self.cfg.gateway_intents,
                            "properties": {
                                "os": platform.system().lower(),
                                "browser": "muse-discord-bridge",
                                "device": "muse-discord-bridge",
                            },
                        },
                    }))
                hello_pending = True
                heartbeat = asyncio.create_task(self.heartbeat(ws, interval))
                try:
                    while True:
                        if hello_pending:
                            raw = await asyncio.wait_for(ws.recv(), timeout=60)
                        else:
                            raw = await ws.recv()
                        await self.handle(ws, json.loads(raw))
                        hello_pending = not self.connected
                finally:
                    heartbeat.cancel()
                    await asyncio.gather(heartbeat, return_exceptions=True)
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd else None
            if code in FATAL_CLOSE_CODES:
                raise FatalGateway(code) from exc
            if code in NEW_SESSION_CLOSE_CODES:
                self.reset_session()
            raise Disconnected(f"connection closed ({code})") from exc

    async def heartbeat(self, ws, interval: float) -> None:
        await asyncio.sleep(interval * random.random())
        while self.acked:
            await self.send_heartbeat(ws)
            await asyncio.sleep(interval)
        await ws.close(code=1012)

    async def send_heartbeat(self, ws) -> None:
        self.acked = False
        await ws.send(json.dumps({"op": 1, "d": self.received_seq}))

    async def handle(self, ws, payload: dict) -> None:
        op = payload["op"]
        if op == 0:
            self.received_seq = payload["s"]
            await self.dispatch(payload["t"], payload["d"])
            self.seq = payload["s"]
        elif op == 1:
            await self.send_heartbeat(ws)
        elif op == 11:
            self.acked = True
            self.inbox.update_status(heartbeat_at=time.time())
        elif op == 7 or op == 9:
            if op == 9 and payload.get("d") is not True:
                self.reset_session()
            await ws.close(code=1012)
            raise Disconnected("Discord requested a new connection")

    async def dispatch(self, event: str, data: dict) -> None:
        if event == "READY":
            if data["user"]["id"] != self.cfg.bot_user_id:
                raise WrongBot("bot_user_id does not match the Discord token")
            self.session_id = data["session_id"]
            self.resume_url = data["resume_gateway_url"]
        if event in {"READY", "RESUMED"}:
            self.connected = True
            self.backoff = 5
            self.inbox.update_status(
                ready=True, bot_id=self.cfg.bot_user_id, heartbeat_at=time.time(),
                fatal_close_code=None, login_failed=False, connection_error=None,
            )
            self.reconcile_requested.set()
            print(f"gateway {event.lower()}", flush=True)
        elif event == "MESSAGE_CREATE" and data.get("guild_id") == self.cfg.guild_id:
            await self.live_message(data)
        elif event in {"THREAD_CREATE", "THREAD_UPDATE"} and data.get("guild_id") == self.cfg.guild_id:
            self.parents[data["id"]] = data.get("parent_id")
        elif event == "THREAD_DELETE" and data.get("guild_id") == self.cfg.guild_id:
            self.parents.pop(data["id"], None)
        elif event == "GUILD_CREATE" and data["id"] == self.cfg.guild_id:
            self.parents.update({item["id"]: None for item in data.get("channels", [])})
            self.parents.update({item["id"]: item.get("parent_id") for item in data.get("threads", [])})
        elif event == "THREAD_LIST_SYNC" and data.get("guild_id") == self.cfg.guild_id:
            self.parents.update({item["id"]: item.get("parent_id") for item in data["threads"]})

    async def is_watched(self, channel: str) -> bool:
        if channel == self.cfg.channel_id:
            return True
        if channel not in self.parents:
            try:
                info = await asyncio.to_thread(self.api.get, f"/channels/{channel}")
            except DiscordHTTPError as exc:
                if exc.status in {403, 404}:
                    return False
                raise
            self.parents[channel] = info.get("parent_id") if info.get("type") in THREAD_TYPES else None
        return self.parents[channel] == self.cfg.channel_id

    async def live_message(self, data: dict) -> None:
        if str(data["id"]) in self.seen_ids or data["author"]["id"] == self.cfg.bot_user_id:
            return
        if not await self.is_watched(data["channel_id"]):
            return
        record = to_record(data, self.cfg)
        if record is None or record["id"] in self.seen_ids:
            return
        route = route_message(record, self.cfg, self.presence)
        sending = self.fast_reply is not None and not self.fast_reply.done()
        cooling = time.monotonic() - self.last_presence < self.cfg.fastpath_cooldown_secs
        if route == "ignore" or (route == "presence" and (sending or cooling)):
            record["handled"] = True
        elif route == "presence":
            record["available_at"] = time.time() + FAST_REPLY_GRACE
        self.inbox.add(record)
        self.seen_ids.add(record["id"])
        if "available_at" in record:
            self.fast_reply = asyncio.create_task(self.reply_to_presence(record))
        self.inbox.update_status(last_event_message_id=record["id"])

    async def reply_to_presence(self, record: dict) -> None:
        try:
            mid = record["id"]
            body = message_body(self.cfg.fastpath_reply, reply_to=mid, nonce=f"p:{mid}")
            await asyncio.to_thread(
                self.api.request, "POST", f"/channels/{record['channel_id']}/messages",
                body, timeout=8, retry_rate_limit=False,
            )
            self.inbox.finish_fast_reply(mid)
            self.last_presence = time.monotonic()
        except Exception as exc:
            print(f"fastpath reply failed; inbox will retry via worker: {error_detail(exc)}", flush=True)

    async def reconcile(self) -> None:
        delay = HISTORY_INTERVAL
        while True:
            try:
                await asyncio.wait_for(self.reconcile_requested.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            self.reconcile_requested.clear()
            if not self.connected:
                continue
            try:
                started = time.time()
                messages = await asyncio.to_thread(
                    fetch_history, self.api, self.cfg, self.history_after, snowflake_at(started),
                )
                records = []
                for message in messages:
                    record = to_record(message, self.cfg, backfilled=True)
                    if record is None or record["id"] in self.seen_ids:
                        continue
                    if route_message(record, self.cfg, self.presence) != "worker":
                        record["handled"] = True
                    records.append(record)
                self.inbox.add_many(records)
                self.seen_ids.update(record["id"] for record in records)
                self.history_after = max(self.history_after, snowflake_at(started - HISTORY_OVERLAP))
                self.inbox.update_status(
                    history_ready=self.connected, history_after=str(self.history_after),
                    history_error=None,
                )
                if records:
                    print(f"reconciled {len(records)} Discord message(s)", flush=True)
                delay = HISTORY_INTERVAL
            except Exception as exc:
                detail = error_detail(exc)
                self.inbox.update_status(history_ready=False, history_error=detail)
                print(f"Discord history reconciliation failed: {detail}", flush=True)
                delay = HISTORY_RETRY


def main() -> int:
    try:
        cfg = load_config()
        inbox = Inbox(cfg)
        with inbox.lock("gateway", blocking=False):
            inbox.require_scope()
            token = read_token(cfg.token_file)
            inbox.update_status(
                scope=inbox.scope, ready=False, history_ready=False, heartbeat_at=0,
                waiting_for_token=token is None, fatal_close_code=None, login_failed=False,
                connection_error=None, configuration_error=None, history_error=None,
            )
            while token is None:
                print("waiting for the bare bot token file", flush=True)
                time.sleep(60)
                token = read_token(cfg.token_file)
            inbox.update_status(waiting_for_token=False)
            asyncio.run(Gateway(cfg, inbox, token).run())
    except BlockingIOError:
        raise SystemExit("another listener is using this state_dir") from None
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
