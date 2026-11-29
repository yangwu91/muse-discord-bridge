import asyncio
import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from bridge_config import BridgeConfig, load_config
from bridge_state import Inbox, read_json
from discord_api import DiscordAPI, DiscordHTTPError, create_message_thread, message_body
from gateway_listener import Disconnected, Gateway, fetch_history, snowflake_at


def config(directory: str) -> BridgeConfig:
    root = Path(directory)
    return BridgeConfig(
        guild_id="10", channel_id="11", bot_user_id="12",
        token_file=root / "discord.key", state_dir=root / "custom state",
        allowed_user_ids=frozenset({"13"}), allowed_bot_ids=frozenset({"14"}),
    )


def message(mid: int, *, channel="11", guild="10", author="13", bot=False,
            mentions=(), content="task") -> dict:
    return {
        "id": str(mid), "guild_id": guild, "channel_id": channel,
        "author": {"id": author, "bot": bot},
        "mentions": [{"id": mid} for mid in mentions], "content": content,
    }


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.inbox = Inbox(config(self.temporary.name))

    def test_poll_coalesces_and_delivers_all_batches(self):
        first = [str(mid) for mid in range(100, 110)]
        second = [str(mid) for mid in range(110, 115)]
        self.inbox.add_many([{"id": mid} for mid in reversed(first + second)])
        self.assertEqual(self.inbox.poll(dry_run=True), (
            "wake", {"message_ids": first, "pending_count": 15},
        ))
        self.assertFalse(self.inbox.wakes.exists())
        self.assertEqual(self.inbox.poll()[1]["message_ids"], first)
        self.assertEqual(self.inbox.poll()[0], "silent")
        lease = self.inbox.claim(first)
        self.assertEqual([message["id"] for message in lease["messages"]], first)
        self.assertEqual(self.inbox.poll()[1]["message_ids"], second)
        self.assertEqual(self.inbox.poll()[0], "silent")
        later_lease = self.inbox.claim(first + second)
        self.assertEqual([message["id"] for message in later_lease["messages"]], second)
        self.assertEqual([message["id"] for message in later_lease["active_messages"]], first)
        self.inbox.update_claim("done", lease["lease_id"], first[:4])
        self.assertEqual(self.inbox.poll()[0], "silent")
        with self.assertRaisesRegex(ValueError, "outside this active lease"):
            self.inbox.update_claim("done", lease["lease_id"], second)
        self.inbox.update_claim("done", lease["lease_id"], first[4:])
        self.inbox.update_claim("done", later_lease["lease_id"], second)
        self.assertEqual(self.inbox.poll()[0], "silent")

    def test_partial_claim_preserves_the_wake_for_remaining_ids(self):
        self.inbox.add_many([{"id": str(mid)} for mid in range(100, 112)])
        self.assertEqual(self.inbox.poll()[1]["message_ids"], [str(mid) for mid in range(100, 110)])
        self.inbox.claim(["100"])
        self.assertEqual(self.inbox.poll()[0], "silent")

        # A running worker can accept the oldest ready batch before waiting on a long operation.
        claim = self.inbox.claim([])
        self.assertEqual([msg["id"] for msg in claim["messages"]],
                         [str(mid) for mid in range(101, 111)])
        self.assertEqual(self.inbox.poll()[1]["message_ids"], ["111"])

    def test_deferred_message_wakes_after_its_blockers_finish(self):
        self.inbox.add_many([{"id": mid} for mid in ("100", "101", "102")])
        blockers = self.inbox.claim(["100", "101"])["lease_id"]
        pending = self.inbox.claim(["102"])["lease_id"]
        with self.assertRaisesRegex(ValueError, "outside this active lease"):
            self.inbox.defer(blockers, "102", 300, ["101"])
        queued = self.inbox.defer(pending, "102", 300, ["100", "101"])
        fresh = Inbox(self.inbox.cfg)
        self.assertEqual(fresh.poll()[0], "silent")
        fresh.update_claim("done", blockers, ["100"])
        self.assertEqual(fresh.poll()[0], "silent")
        fresh.update_claim("done", blockers, ["101"])
        self.assertEqual(fresh.poll()[1]["message_ids"], ["102"])
        resumed = fresh.claim(["102"])
        self.assertEqual(resumed["messages"][0]["deferred"], queued)
        fresh.update_claim("done", resumed["lease_id"], ["102"])
        self.assertEqual(read_json(fresh.deferred), {})
        self.assertEqual(fresh.poll()[0], "silent")

    def test_deferred_message_rechecks_on_schedule_with_other_work_active(self):
        self.inbox.add_many([{"id": "100"}, {"id": "101"}])
        now = time.time()
        with patch("bridge_state.time.time", return_value=now):
            work = self.inbox.claim(["100"])["lease_id"]
            new = self.inbox.claim(["101"])["lease_id"]
            self.inbox.defer(new, "101", 60, [])
            self.assertEqual(self.inbox.poll()[0], "silent")
        with patch("bridge_state.time.time", return_value=now + 60):
            self.assertEqual(self.inbox.poll()[1]["message_ids"], ["101"])
            self.assertEqual(self.inbox.claim(["101"])["active_messages"], [{"id": "100"}])
            self.inbox.update_claim("done", work, ["100"])

    def test_crashed_worker_and_legacy_claims_expire(self):
        self.inbox.add({"id": "123"})
        legacy = self.inbox.directory / "claimed_ids.txt"
        legacy.write_text("123\n", encoding="utf-8")
        now = time.time()
        os.utime(legacy, (now, now))
        self.assertEqual(self.inbox.poll()[0], "silent")
        later = now + self.inbox.cfg.claim_ttl_secs + 1
        with patch("bridge_state.time.time", return_value=later):
            self.assertEqual(self.inbox.poll()[0], "wake")
            first = self.inbox.claim(["123"])["lease_id"]
        with patch("bridge_state.time.time", return_value=later * 2 - now):
            self.assertEqual(self.inbox.poll()[0], "wake")
            second = self.inbox.claim(["123"])["lease_id"]
            self.assertNotEqual(first, second)
            with self.assertRaisesRegex(ValueError, "active lease"):
                self.inbox.update_claim("done", first, ["123"])
            self.inbox.update_claim("done", second, ["123"])
        self.assertEqual(self.inbox.poll()[0], "silent")

    def test_unacknowledged_wake_retries_and_release_unblocks(self):
        self.inbox.add({"id": "123"})
        now = time.time()
        with patch("bridge_state.time.time", return_value=now):
            self.assertEqual(self.inbox.poll()[0], "wake")
            self.assertEqual(self.inbox.poll()[0], "silent")
        with patch("bridge_state.time.time", return_value=now + self.inbox.cfg.wake_retry_secs):
            self.assertEqual(self.inbox.poll()[0], "wake")
            lease = self.inbox.claim(["123"])["lease_id"]
            self.inbox.update_claim("renew", lease, [])
            self.inbox.update_claim("release", lease, [])
            self.assertEqual(self.inbox.poll()[0], "wake")

    def test_partial_append_and_receipt_before_claim_removal(self):
        self.inbox.add({"id": "100"})
        lease = self.inbox.claim(["100"])["lease_id"]
        with self.inbox.messages.open("ab") as stream:
            stream.write(b'{"id":')
        self.inbox.add({"id": "101"})
        self.inbox.finish_fast_reply("100")
        self.assertEqual(self.inbox.poll()[1]["message_ids"], ["101"])
        self.assertEqual(self.inbox.update_claim("done", lease, ["100"]), ["100"])

    def test_health_requires_a_current_process_and_heartbeat(self):
        with self.inbox.lock():
            with patch.dict(os.environ, {"INVOCATION_ID": "current"}):
                self.inbox.update_status(
                    ready=True, history_ready=True, heartbeat_at=time.time(),
                )
        self.assertEqual(self.inbox.health(os.getpid() + 1)[0], 1)
        self.assertEqual(self.inbox.health(os.getpid(), "old")[0], 1)
        self.assertEqual(self.inbox.health(os.getpid(), "current")[0], 0)
        self.inbox.update_status(heartbeat_at=time.time() - 121)
        self.assertEqual(self.inbox.health(os.getpid())[0], 1)
        self.inbox.update_status(fatal_close_code=4014)
        self.assertEqual(self.inbox.health(os.getpid()), (2, "gateway fatal close code 4014"))


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.cfg = config(self.temporary.name)
        self.inbox = Inbox(self.cfg)
        self.gateway = Gateway(self.cfg, self.inbox, "dummy")
        self.gateway.api = Mock()

    async def test_non_resumable_session_clears_gateway_resume_state(self):
        self.gateway.session_id = "example"
        self.gateway.resume_url = "wss://gateway.discord.gg"
        self.gateway.seq = 100
        ws = AsyncMock()
        with self.assertRaises(Disconnected):
            await self.gateway.handle(ws, {"op": 9, "d": False})
        ws.close.assert_awaited_once_with(code=1012)
        self.assertIsNone(self.gateway.session_id)
        self.assertIsNone(self.gateway.resume_url)
        self.assertIsNone(self.gateway.seq)

    async def test_guild_and_sender_filters_and_addressed_bot_reply(self):
        gateway = self.gateway
        ws = AsyncMock()
        gateway.parents["20"] = "11"
        messages = [
            message(101, guild="55", mentions=("12",)),
            message(102, author="55", mentions=("12",)),
            message(103, channel="20", author="14", bot=True),
            message(104, channel="20", author="14", bot=True, mentions=("12",)),
            message(105, channel="20", author="13"),
            message(106, author="12", bot=True, mentions=("12",)),
            {
                **message(107, author="14", bot=True),
                "type": 19, "message_reference": {"message_id": "90"},
                "referenced_message": {"author": {"id": "12"}},
            },
            message(108, author="99", bot=True, mentions=("12",)),
        ]
        for seq, msg in enumerate(messages + [messages[-1]]):
            await gateway.handle(ws, {"op": 0, "s": seq, "t": "MESSAGE_CREATE", "d": msg})
        self.assertEqual(list(self.inbox.records()), ["102", "103", "104", "105", "107", "108"])
        self.assertEqual(self.inbox.poll()[1]["message_ids"], ["104", "105", "107"])
        gateway.api.get.assert_not_called()

    async def test_default_sender_access_accepts_members_and_addressed_bots(self):
        cfg = BridgeConfig(
            guild_id="10", channel_id="11", bot_user_id="12",
            token_file=self.cfg.token_file, state_dir=self.cfg.state_dir,
        )
        inbox = Inbox(cfg)
        gateway = Gateway(cfg, inbox, "dummy")
        gateway.parents["20"] = "11"
        messages = [
            message(101, author="98", mentions=("12",)),
            message(102, author="99", bot=True, mentions=("12",)),
            message(103, channel="20", author="98"),
            message(104, channel="20", author="99", bot=True),
            message(105, author="98"),
            message(106, author="12", bot=True, mentions=("12",)),
        ]
        for msg in messages:
            await gateway.live_message(msg)
        self.assertEqual(inbox.poll()[1]["message_ids"], ["101", "102", "103"])

    async def test_failed_presence_reply_is_kept_for_the_worker(self):
        self.gateway.api.request.side_effect = DiscordHTTPError(500, {})
        await self.gateway.live_message(message(101, mentions=("12",), content="<@12> 在吗？"))
        await self.gateway.fast_reply
        self.assertFalse(self.inbox.processed.exists())
        with patch("bridge_state.time.time", return_value=time.time() + 60):
            self.assertEqual(self.inbox.poll()[1]["message_ids"], ["101"])

    async def test_presence_with_attachments_goes_to_worker(self):
        msg = message(101, mentions=("12",), content="<@12>")
        msg["attachments"] = [{"id": "21", "filename": "request.txt"}]
        await self.gateway.live_message(msg)
        self.gateway.api.request.assert_not_called()
        self.assertEqual(self.inbox.poll()[1]["message_ids"], ["101"])

    async def test_everyone_uses_discord_metadata_and_sender_permissions(self):
        gateway = self.gateway
        messages = [
            {**message(101, content="@everyone The meeting room changed"), "mention_everyone": True},
            {**message(102, author="55", content="@everyone new task"), "mention_everyone": True},
            message(103, content="The text `@everyone` is a Discord mention format"),
            {**message(104, author="14", bot=True), "mention_everyone": True},
            {**message(105, author="99", bot=True), "mention_everyone": True},
        ]
        for msg in messages:
            await gateway.live_message(msg)
        self.assertEqual(self.inbox.poll()[1]["message_ids"], ["101", "104"])
        self.assertTrue(self.inbox.records()["101"]["mention_everyone"])
        self.assertFalse(self.inbox.records()["103"]["mention_everyone"])
        gateway.api.request.assert_not_called()

    async def test_acknowledgments_reach_the_worker_with_the_full_message(self):
        contents = ["<@12> 收到", "<@12> 收到，交付时间改到了周五"]
        for mid, content in enumerate(contents, 101):
            await self.gateway.live_message(message(mid, mentions=("12",), content=content))
        claimed = self.inbox.claim(["101", "102"])
        self.assertEqual([msg["content"] for msg in claimed["messages"]], contents)
        self.gateway.api.request.assert_not_called()

    async def test_reconciliation_keeps_checkpoint_when_failed_and_deduplicates(self):
        gateway = self.gateway
        gateway.connected = True
        previous = read_json(self.inbox.status)["history_after"]
        await gateway.live_message(message(102, mentions=("12",)))
        self.assertEqual(read_json(self.inbox.status)["history_after"], previous)
        gateway.history_after = snowflake_at(time.time() - 120)
        self.inbox.update_status(history_after=str(gateway.history_after))
        failed_cursor = str(gateway.history_after)
        recovered = [
            {**message(101, content="@everyone New task"), "mention_everyone": True},
            message(102, mentions=("12",)),
        ]

        def fetch(_api, _cfg, after, _before):
            self.assertEqual(str(after), failed_cursor)
            if not read_json(self.inbox.status).get("history_error"):
                raise DiscordHTTPError(503, {})
            self.assertEqual(read_json(self.inbox.status)["history_after"], failed_cursor)
            return recovered

        with patch("gateway_listener.fetch_history", side_effect=fetch), patch(
            "gateway_listener.HISTORY_RETRY", 0.02,
        ):
            runner = asyncio.create_task(gateway.reconcile())
            try:
                gateway.reconcile_requested.set()
                for _ in range(50):
                    if read_json(self.inbox.status).get("history_ready"):
                        break
                    await asyncio.sleep(0.01)
                self.assertTrue(read_json(self.inbox.status)["history_ready"])
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
        self.assertEqual(list(self.inbox.records()), ["102", "101"])
        self.assertEqual(self.inbox.poll()[1]["message_ids"], ["101", "102"])


class HistoryTests(unittest.TestCase):
    def test_uses_guild_threads_and_pages_history_newest_to_oldest(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = config(directory)
            now = time.time()
            start = snowflake_at(now - 3600)
            cutoff = snowflake_at(now)
            recent = datetime.fromtimestamp(now - 60, timezone.utc).isoformat()
            old = datetime.fromtimestamp(now - 7200, timezone.utc).isoformat()
            archived = {"thread_metadata": {"archive_timestamp": recent}}
            older = {"thread_metadata": {"archive_timestamp": old}}
            large_channel = [message(start + n) for n in range(1, 152)]
            channels = {
                "11": large_channel,
                "21": [message(start + 152, channel="21")],
                "22": [message(start + 153, channel="22")],
                "23": [message(start + 154, channel="23")],
                "29": [message(start + 155, channel="29")],
            }

            def get(path: str):
                route = urlsplit(path)
                params = parse_qs(route.query)
                before = params.get("before", [None])[0]
                if route.path == "/channels/11":
                    return {"id": "11", "type": 0, "guild_id": "10"}
                if route.path == "/guilds/10/threads/active":
                    return {"threads": [{"id": "21", "parent_id": "11"},
                                        {"id": "25", "parent_id": "99"}]}
                if route.path == "/channels/11/threads/archived/public":
                    if before:
                        self.assertEqual(before, recent)
                        return {"threads": [{"id": "27", **older}], "has_more": False}
                    return {"threads": [{"id": "22", **archived}], "has_more": True}
                if route.path == "/channels/11/users/@me/threads/archived/private":
                    if before:
                        self.assertEqual(before, "28")
                        return {"threads": [{"id": "23", **archived}], "has_more": False}
                    return {"threads": [{"id": "30", **older}, {"id": "29", **archived},
                                        {"id": "28", **older}], "has_more": True}
                target = route.path.split("/")[2]
                return list(reversed([msg for msg in channels[target] if int(msg["id"]) < int(before)]))[:100]

            api = Mock()
            api.get.side_effect = get
            recovered = fetch_history(api, cfg, start, cutoff)
            self.assertEqual([int(msg["id"]) - start for msg in recovered], list(range(1, 156)))


class RestTests(unittest.TestCase):
    def test_reply_does_not_ping_and_direct_assignment_allows_only_chosen_user(self):
        body = message_body("<@14> task @everyone", reply_to="20", mention_ids=["14"], nonce="task20")
        self.assertEqual(body["allowed_mentions"], {"parse": [], "users": ["14"], "replied_user": False})
        self.assertEqual(body["message_reference"], {"message_id": "20"})
        self.assertTrue(body["enforce_nonce"])

    def test_mthread_reuses_existing_thread(self):
        api = Mock()
        thread = {"id": "20", "parent_id": "11", "type": 11}
        api.request.side_effect = [DiscordHTTPError(400, {"code": 160004}), (200, thread)]
        self.assertEqual(create_message_thread(api, "11", "20", "Task"), (200, thread))
        api.request.assert_called_with("GET", "/channels/20")

    def test_rate_limit_uses_discord_retry_after(self):
        with tempfile.TemporaryDirectory() as directory:
            api = DiscordAPI(config(directory), "dummy")
            api.opener = Mock()
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.status = 200
            response.read.return_value = b'{"ok": true}'
            api.opener.open.side_effect = [
                urllib.error.HTTPError(
                    "https://discord.com/api/v10/users/@me", 429, "rate limited", {},
                    io.BytesIO(b'{"retry_after": 0.5}'),
                ),
                response,
            ]
            with patch("discord_api.time.sleep") as wait:
                self.assertEqual(api.get("/users/@me"), {"ok": True})
            wait.assert_called_once_with(0.5)

    def test_legacy_owner_and_relative_state_location(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bridge.json"
            path.write_text(json.dumps({
                "guild_id": "10", "channel_id": "11", "bot_user_id": "12",
                "owner_user_id": "13", "allowed_user_ids": ["15"],
                "token_file": "bot.key", "state_dir": "relative state",
            }))
            with patch("bridge_config.CONFIG_FILE", path), patch("bridge_config.PROJECT_ROOT", path.parent):
                cfg = load_config()
            self.assertEqual(cfg.allowed_user_ids, {"13", "15"})
            self.assertEqual(cfg.state_dir, path.parent / "relative state")

    def test_sender_defaults_and_explicit_empty_bot_allowlist(self):
        template = Path(__file__).resolve().parents[1] / "config" / "bridge.example.json"
        raw = json.loads(template.read_text(encoding="utf-8"))
        raw.update(guild_id="10", channel_id="11", bot_user_id="12")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bridge.json"
            with patch("bridge_config.CONFIG_FILE", path):
                path.write_text(json.dumps(raw), encoding="utf-8")
                cfg = load_config()
                self.assertFalse(cfg.allowed_user_ids)
                self.assertIsNone(cfg.allowed_bot_ids)
                del raw["allowed_bot_ids"]
                path.write_text(json.dumps(raw), encoding="utf-8")
                self.assertIsNone(load_config().allowed_bot_ids)
                raw["allowed_bot_ids"] = []
                path.write_text(json.dumps(raw), encoding="utf-8")
                self.assertEqual(load_config().allowed_bot_ids, frozenset())


if __name__ == "__main__":
    unittest.main()
