"""Shared configuration for the listener, inbox hook, and Discord CLI."""
import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / "config" / "bridge.json"
API_BASE = "https://discord.com/api/v10"


@dataclass(frozen=True)
class BridgeConfig:
    guild_id: str
    channel_id: str
    bot_user_id: str
    token_file: Path
    state_dir: Path
    allowed_user_ids: frozenset[str] = frozenset()
    allowed_bot_ids: frozenset[str] | None = None
    api_base: str = API_BASE
    gateway_intents: int = 33281  # GUILDS | GUILD_MESSAGES | MESSAGE_CONTENT
    proxy: str = ""
    fastpath_enabled: bool = True
    fastpath_reply: str = "在，机器人在线 ✅"
    fastpath_cooldown_secs: int = 30
    fastpath_presence_phrases: tuple[str, ...] = ()
    wake_retry_secs: int = 300
    claim_ttl_secs: int = 1800


def discord_id(value: object) -> str:
    sid = str(value)
    if not (sid.isascii() and sid.isdecimal() and 0 < int(sid) < 2**64):
        raise ValueError("expected a Discord numeric ID")
    return sid


def _path(value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def _id_set(values: object) -> set[str]:
    if not isinstance(values, list):
        raise ValueError("allowed IDs must be a JSON array")
    return set(map(discord_id, values))


def load_config() -> BridgeConfig:
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        fastpath = raw.get("fastpath") or {}
        allowed_users = _id_set(raw.get("allowed_user_ids", []))
        if raw.get("owner_user_id"):
            allowed_users.add(discord_id(raw["owner_user_id"]))
        allowed_bots = raw.get("allowed_bot_ids")
        api_base = raw.get("api_base", API_BASE).rstrip("/")
        api = urlsplit(api_base)
        if api.scheme != "https" or api.netloc != "discord.com" or api.query or api.fragment:
            raise ValueError("api_base must be a Discord HTTPS API URL")
        cfg = BridgeConfig(
            guild_id=discord_id(raw["guild_id"]),
            channel_id=discord_id(raw["channel_id"]),
            bot_user_id=discord_id(raw["bot_user_id"]),
            token_file=_path(raw["token_file"]),
            state_dir=_path(raw.get("state_dir", "state")),
            allowed_user_ids=frozenset(allowed_users),
            allowed_bot_ids=None if allowed_bots is None else frozenset(_id_set(allowed_bots)),
            api_base=api_base,
            gateway_intents=int(raw.get("gateway_intents", 33281)),
            proxy=raw.get("proxy") or "",
            fastpath_enabled=fastpath.get("enabled", True),
            fastpath_reply=fastpath.get("reply", BridgeConfig.fastpath_reply),
            fastpath_cooldown_secs=int(fastpath.get("cooldown_secs", 30)),
            fastpath_presence_phrases=tuple(fastpath.get("presence_phrases", [])),
            wake_retry_secs=int(raw.get("wake_retry_secs", 300)),
            claim_ttl_secs=int(raw.get("claim_ttl_secs", 1800)),
        )
        if not (cfg.wake_retry_secs > 0 and cfg.claim_ttl_secs > 0):
            raise ValueError("wake_retry_secs and claim_ttl_secs must be positive")
        if not (
            isinstance(cfg.fastpath_enabled, bool)
            and isinstance(cfg.fastpath_reply, str)
            and 1 <= len(cfg.fastpath_reply) <= 2000
            and cfg.fastpath_cooldown_secs >= 0
            and all(isinstance(phrase, str) for phrase in cfg.fastpath_presence_phrases)
        ):
            raise ValueError("invalid fastpath configuration")
        return cfg
    except FileNotFoundError as exc:
        raise ValueError("create config/bridge.json from config/bridge.example.json") from exc
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid config/bridge.json: {exc}") from exc


def read_token(token_file: Path) -> str | None:
    """Read a bare token without assuming a particular Discord token format."""
    try:
        token = token_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    if not token or token == "PASTE_BOT_TOKEN_HERE" or any(c.isspace() for c in token):
        return None
    return token if token.isascii() else None


def validate_install() -> None:
    cfg = load_config()
    if read_token(cfg.token_file) is None:
        raise ValueError("token_file must contain the bare bot token")
    cfg.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not os.access(cfg.state_dir, os.W_OK):
        raise ValueError("state_dir must be writable by the bridge service account")


if __name__ == "__main__":
    try:
        validate_install()
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
