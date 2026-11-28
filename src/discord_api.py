#!/usr/bin/env python3
"""Discord Bot REST client and CLI for reading and posting in channels/threads."""
import argparse
import json
import time
import urllib.error
import urllib.request

from bridge_config import BridgeConfig, discord_id, load_config, read_token

USER_AGENT = "DiscordBot (https://github.com/discord/discord-api-docs, 1.2)"
THREAD_TYPES = {10, 11, 12}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class DiscordHTTPError(RuntimeError):
    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self.payload = payload
        self.code = payload.get("code") if isinstance(payload, dict) else None
        super().__init__(f"Discord HTTP {status}" + (f" (code {self.code})" if self.code else ""))


def _decode(raw: bytes) -> object:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (UnicodeError, json.JSONDecodeError):
        return raw.decode("utf-8", errors="replace")


class DiscordAPI:
    def __init__(self, cfg: BridgeConfig, token: str) -> None:
        self.base = cfg.api_base
        self.token = token
        proxies = {"https": cfg.proxy} if cfg.proxy else None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), NoRedirect())

    def request(
        self, method: str, path: str, body: dict | None = None, *,
        timeout: int = 15, retry_rate_limit: bool = True,
    ) -> tuple[int, object]:
        headers = {"Authorization": f"Bot {self.token}", "User-Agent": USER_AGENT}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        for attempt in range(2):
            try:
                with self.opener.open(req, timeout=timeout) as response:
                    return response.status, _decode(response.read())
            except urllib.error.HTTPError as exc:
                with exc:
                    payload = _decode(exc.read())
                if exc.code == 429 and retry_rate_limit and attempt == 0:
                    delay = exc.headers.get("Retry-After")
                    if isinstance(payload, dict):
                        delay = payload.get("retry_after", delay)
                    try:
                        seconds = float(delay)
                    except (ValueError, TypeError):
                        seconds = -1
                    if 0 <= seconds <= 30:
                        time.sleep(seconds)
                        continue
                raise DiscordHTTPError(exc.code, payload) from None
        raise AssertionError("unreachable")

    def get(self, path: str) -> object:
        return self.request("GET", path)[1]


def message_body(
    content: str, *, reply_to: str | None = None,
    mention_ids: tuple[str, ...] | list[str] = (), nonce: str | None = None,
) -> dict:
    body = {
        "content": content,
        "allowed_mentions": {"parse": [], "users": list(mention_ids), "replied_user": False},
    }
    if reply_to:
        body["message_reference"] = {"message_id": reply_to}
    if nonce:
        body.update(nonce=nonce, enforce_nonce=True)
    return body


def create_message_thread(
    api: DiscordAPI, channel: str, message: str, name: str,
) -> tuple[int, object]:
    try:
        return api.request("POST", f"/channels/{channel}/messages/{message}/threads",
                           {"name": name, "auto_archive_duration": 1440})
    except DiscordHTTPError as exc:
        if exc.code != 160004:  # A thread already exists for the source message.
            raise
        status, thread = api.request("GET", f"/channels/{message}")
        if thread.get("parent_id") != channel or thread.get("type") not in THREAD_TYPES:
            raise exc
        return status, thread


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("me")
    for name in ("channel", "message", "messages", "post", "reply", "thread", "mthread", "threadadd"):
        command = commands.add_parser(name)
        command.add_argument("channel_id", type=discord_id)
        if name in {"message", "reply", "mthread"}:
            command.add_argument("message_id", type=discord_id)
        if name == "messages":
            command.add_argument("limit", nargs="?", type=int, default=5, choices=range(1, 101),
                                 metavar="1..100")
        if name in {"post", "reply"}:
            command.add_argument("content")
            command.add_argument("--mention", action="append", type=discord_id, default=[])
            command.add_argument("--nonce", help="reuse a stable nonce on retries (1–25 characters)")
        if name in {"thread", "mthread"}:
            command.add_argument("name")
        if name == "thread":
            command.add_argument("visibility", nargs="?", choices=["public", "private"],
                                 default="public")
        if name == "threadadd":
            command.add_argument("user_id", type=discord_id)
    args = parser.parse_args()
    try:
        cfg = load_config()
        token = read_token(cfg.token_file)
        if token is None:
            raise ValueError("token_file must contain the bare bot token")
        status, payload = run_command(DiscordAPI(cfg, token), args)
    except DiscordHTTPError as exc:
        status, payload = exc.status, exc.payload
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps({"status": status, "payload": payload}, ensure_ascii=False))
    return 0 if 200 <= status < 300 else 1


def run_command(api: DiscordAPI, args: argparse.Namespace) -> tuple[int, object]:
    cmd = args.command
    if cmd == "me":
        return api.request("GET", "/users/@me")
    channel = f"/channels/{args.channel_id}"
    if cmd == "channel":
        return api.request("GET", channel)
    if cmd == "message":
        return api.request("GET", f"{channel}/messages/{args.message_id}")
    if cmd == "messages":
        return api.request("GET", f"{channel}/messages?limit={args.limit}")
    if cmd in {"post", "reply"}:
        if args.nonce is not None and not 1 <= len(args.nonce) <= 25:
            raise ValueError("--nonce must contain 1–25 characters")
        body = message_body(
            args.content, reply_to=getattr(args, "message_id", None),
            mention_ids=args.mention, nonce=args.nonce,
        )
        return api.request("POST", f"{channel}/messages", body)
    if cmd == "thread":
        thread_type = 12 if args.visibility == "private" else 11
        return api.request("POST", f"{channel}/threads", {
            "name": args.name, "type": thread_type, "auto_archive_duration": 1440,
        })
    if cmd == "mthread":
        return create_message_thread(api, args.channel_id, args.message_id, args.name)
    return api.request("PUT", f"{channel}/thread-members/{args.user_id}")


if __name__ == "__main__":
    raise SystemExit(main())
