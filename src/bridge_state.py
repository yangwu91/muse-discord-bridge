#!/usr/bin/env python3
"""File-backed inbox, wake batching, worker leases, and deferred messages."""
import argparse
import fcntl
import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from bridge_config import BridgeConfig, discord_id, load_config

BATCH_SIZE = 10


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: dict) -> None:
    """Publish the complete file to other readers via an atomic rename."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def append_lines(path: Path, *lines: str) -> None:
    fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, "ab+") as stream:
        if stream.seek(0, os.SEEK_END):
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                stream.write(b"\n")
        stream.write(("\n".join(lines) + "\n").encode("utf-8"))
        stream.flush()
        os.fsync(stream.fileno())


class Inbox:
    def __init__(self, cfg: BridgeConfig) -> None:
        self.cfg = cfg
        self.directory = cfg.state_dir
        self.messages = self.directory / "inbox.jsonl"
        self.processed = self.directory / "processed_ids.txt"
        self.claims = self.directory / "claims.json"
        self.deferred = self.directory / "deferred.json"
        self.wakes = self.directory / "wake_state.json"
        self.status = self.directory / "gateway_status.json"

    @property
    def scope(self) -> list[str]:
        return [self.cfg.guild_id, self.cfg.channel_id, self.cfg.bot_user_id]

    def require_scope(self) -> None:
        previous = read_json(self.status)
        if previous.get("scope", self.scope) != self.scope or previous.get(
            "bot_id", self.cfg.bot_user_id
        ) != self.cfg.bot_user_id:
            raise ValueError("state_dir belongs to another Discord server, channel, or bot")

    @contextmanager
    def lock(self, name: str = "inbox", *, blocking: bool = True):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.directory / f".{name}.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "rb") as stream:
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(stream, flags)
            yield

    def records(self) -> dict[str, dict]:
        found = {}
        try:
            with self.messages.open("rb") as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                        found.setdefault(discord_id(record["id"]), record)
                    except (KeyError, TypeError, ValueError, UnicodeError):
                        continue
        except FileNotFoundError:
            pass
        return found

    @staticmethod
    def _ids(path: Path) -> set[str]:
        try:
            return set(path.read_text(encoding="utf-8").split())
        except FileNotFoundError:
            return set()

    def add(self, record: dict) -> None:
        self.add_many([record])

    def add_many(self, records: list[dict]) -> None:
        if not records:
            return
        with self.lock():
            append_lines(self.messages, *(json.dumps(record, ensure_ascii=False) for record in records))

    def finish_fast_reply(self, mid: str) -> None:
        with self.lock():
            append_lines(self.processed, mid)

    def _active_claims(self, now: float, done: set[str]) -> dict:
        claims = {
            mid: claim for mid, claim in read_json(self.claims).items()
            if mid not in done and isinstance(claim, dict)
            and isinstance(claim.get("until"), (float, int))
            and claim["until"] > now
        }
        legacy = self.directory / "claimed_ids.txt"
        try:
            until = legacy.stat().st_mtime + self.cfg.claim_ttl_secs
        except FileNotFoundError:
            return claims
        if until > now:
            for mid in self._ids(legacy) - done:
                claims.setdefault(mid, {"until": until})
        return claims

    @staticmethod
    def _pending(
        now: float, done: set[str], records: dict[str, dict], deferred: dict[str, dict],
    ) -> dict[str, dict]:
        waiting = {
            mid for mid, entry in deferred.items()
            if entry["retry_at"] > now
            and (not entry["blocked_by"] or not done.issuperset(entry["blocked_by"]))
        }
        return {
            mid: record for mid, record in records.items()
            if mid not in done and mid not in waiting
            and not record.get("handled")
            and record.get("available_at", 0) <= now
        }

    def poll(self, *, dry_run: bool = False) -> tuple[str, dict]:
        with self.lock():
            now = time.time()
            done = self._ids(self.processed)
            pending = self._pending(now, done, self.records(), read_json(self.deferred))
            claims = self._active_claims(now, done)
            available = sorted(pending.keys() - claims.keys(), key=int)
            waiting = read_json(self.wakes)
            waiting_ids = set(waiting.get("ids", []))
            expires = waiting.get("at", 0) + self.cfg.wake_retry_secs
            batch = []
            if not (waiting_ids.intersection(available) and expires > now):
                batch = available[:BATCH_SIZE]
                if batch and not dry_run:
                    write_json(self.wakes, {"ids": batch, "at": now})
            return ("wake" if batch else "silent"), {
                "message_ids": batch,
                "pending_count": len(available),
            }

    def claim(self, ids: list[str]) -> dict:
        with self.lock():
            now = time.time()
            done = self._ids(self.processed)
            records = self.records()
            deferred = read_json(self.deferred)
            claims = self._active_claims(now, done)
            pending = self._pending(now, done, records, deferred)
            available = pending.keys() - claims.keys()
            candidates = dict.fromkeys(ids) if ids else sorted(available, key=int)
            selected = [mid for mid in candidates if mid in available][:BATCH_SIZE]
            if not selected:
                return {"lease_id": None, "messages": []}
            lease = uuid4().hex
            expires = now + self.cfg.claim_ttl_secs
            active = [records[mid] for mid in sorted(claims.keys() & records.keys(), key=int)]
            claims.update({mid: {"lease_id": lease, "until": expires} for mid in selected})
            self._save_claims(claims)
            notified = read_json(self.wakes)
            notified_ids = notified.get("ids", [])
            remaining = [mid for mid in notified_ids if mid not in selected]
            if remaining != notified_ids:
                if remaining:
                    write_json(self.wakes, {**notified, "ids": remaining})
                else:
                    self.wakes.unlink(missing_ok=True)
            return {
                "lease_id": lease,
                "expires_at": expires,
                "messages": [{**pending[mid], "deferred": deferred.get(mid)} for mid in selected],
                "active_messages": active,
            }

    def _save_claims(self, claims: dict) -> None:
        write_json(self.claims, {mid: claim for mid, claim in claims.items() if "lease_id" in claim})

    def defer(self, lease: str, mid: str, retry_in: int, blocked_by: list[str]) -> dict:
        if retry_in <= 0:
            raise ValueError("--retry-in must be a positive number of seconds")
        if mid in blocked_by:
            raise ValueError("a message cannot block itself")
        with self.lock():
            now = time.time()
            claims = self._active_claims(now, self._ids(self.processed))
            if claims.get(mid, {}).get("lease_id") != lease:
                raise ValueError("message is outside this active lease")
            deferred = read_json(self.deferred)
            entry = {"retry_at": now + retry_in, "blocked_by": list(dict.fromkeys(blocked_by))}
            deferred[mid] = entry
            # Save the retry before releasing the lease so a crash leaves the message recoverable.
            write_json(self.deferred, deferred)
            del claims[mid]
            self._save_claims(claims)
            return entry

    def update_claim(self, action: str, lease: str, ids: list[str]) -> list[str]:
        with self.lock():
            now = time.time()
            done = self._ids(self.processed)
            claims = self._active_claims(now, done)
            held = {mid for mid, claim in claims.items() if claim.get("lease_id") == lease}
            selected = set(ids) if ids else held
            already_done = done if action == "done" else set()
            if not selected <= held | already_done:
                raise ValueError("one or more messages are outside this active lease")
            if not selected:
                raise ValueError("no messages remain in this active lease")
            if action == "done":
                if new := selected - already_done:
                    append_lines(self.processed, *sorted(new, key=int))
                deferred = read_json(self.deferred)
                if selected & deferred.keys():
                    write_json(self.deferred, {
                        mid: entry for mid, entry in deferred.items() if mid not in selected
                    })
            for mid in selected & held:
                if action == "renew":
                    claims[mid]["until"] = now + self.cfg.claim_ttl_secs
                else:
                    del claims[mid]
            self._save_claims(claims)
            return sorted(selected, key=int)

    def update_status(self, **fields: object) -> None:
        current = read_json(self.status)
        current.update(
            fields, updated_at=time.time(), pid=os.getpid(),
            invocation_id=os.environ.get("INVOCATION_ID"),
        )
        write_json(self.status, current)

    def health(self, pid: int, invocation_id: str | None = None) -> tuple[int, str]:
        status = read_json(self.status)
        if not pid or status.get("pid") != pid or (
            invocation_id and status.get("invocation_id") != invocation_id
        ):
            return 1, "waiting for a status update from the current listener"
        if status.get("fatal_close_code"):
            return 2, f"gateway fatal close code {status['fatal_close_code']}"
        if status.get("configuration_error"):
            return 2, status["configuration_error"]
        if status.get("waiting_for_token") or status.get("login_failed"):
            return 2, "Discord bot token missing or rejected"
        if not status.get("ready"):
            return 1, status.get("connection_error") or "gateway is connecting"
        if time.time() - status.get("heartbeat_at", 0) > status.get("heartbeat_timeout", 120):
            return 1, "gateway heartbeat acknowledgement is stale"
        if not status.get("history_ready"):
            return 1, status.get("history_error") or "waiting for Discord history reconciliation"
        return 0, "gateway connected and history reconciled"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("poll").add_argument("--dry-run", action="store_true")
    commands.add_parser("claim").add_argument(
        "ids", nargs="*", type=discord_id, help="message IDs (default: oldest ready batch)",
    )
    defer = commands.add_parser("defer")
    defer.add_argument("lease_id")
    defer.add_argument("id", type=discord_id)
    defer.add_argument("--retry-in", required=True, type=int, metavar="SECONDS")
    defer.add_argument("--blocked-by", action="append", type=discord_id, default=[], metavar="ID")
    health = commands.add_parser("health")
    health.add_argument("pid", type=int)
    health.add_argument("--invocation-id")
    for action in ("renew", "done", "release"):
        command = commands.add_parser(action)
        command.add_argument("lease_id")
        command.add_argument("ids", nargs="+" if action == "done" else "*", type=discord_id)
    args = parser.parse_args()
    try:
        inbox = Inbox(load_config())
        inbox.require_scope()
        if args.command == "poll":
            decision, payload = inbox.poll(dry_run=args.dry_run)
            print(decision)
            print(json.dumps(payload, ensure_ascii=False))
            return 0
        if args.command == "health":
            code, reason = inbox.health(args.pid, args.invocation_id)
            print(reason)
            return code
        if args.command == "claim":
            result = inbox.claim(args.ids)
        elif args.command == "defer":
            result = inbox.defer(args.lease_id, args.id, args.retry_in, args.blocked_by)
        else:
            result = {"message_ids": inbox.update_claim(args.command, args.lease_id, args.ids)}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
